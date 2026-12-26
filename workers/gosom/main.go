// Gosom worker: the pinned runner behind the bounded JSONL protocol.
//
// The worker owns no durable state and never opens the database. It streams
// result batches as chunk frames and reports job failure as classified_error
// frames, because the runner's writer and its return value both stay silent
// when a job fails (Phase 0 evidence).
//
// Transport note: the runner's fileRunner always injects a browser fetcher and
// upstream exposes no launch-argument hook, so a locally signed fixture
// certificate cannot be trusted. This worker builds the same scrapemate app
// with its plain HTTP fetcher, the only non-browser path upstream. The
// constructor contract of filerunner.NewWithResultWriter is proven separately.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/gosom/google-maps-scraper/deduper"
	"github.com/gosom/google-maps-scraper/exiter"
	"github.com/gosom/google-maps-scraper/gmaps"
	"github.com/gosom/google-maps-scraper/runner"
	"github.com/gosom/scrapemate"
	"github.com/gosom/scrapemate/scrapemateapp"
)

type limits struct {
	MaxFrameBytes int `json:"max_frame_bytes"`
	MaxRecords    int `json:"max_records"`
	CreditBytes   int `json:"credit_bytes"`
}

type request struct {
	Queries     []string `json:"queries"`
	Lang        string   `json:"lang"`
	Geo         string   `json:"geo"`
	Zoom        int      `json:"zoom"`
	Radius      float64  `json:"radius"`
	MaxDepth    int      `json:"max_depth"`
	Concurrency int      `json:"concurrency"`
}

type handshake struct {
	Type       string  `json:"type"`
	Protocol   string  `json:"protocol"`
	JobID      string  `json:"job_id"`
	SeedID     string  `json:"seed_id"`
	Generation int     `json:"generation"`
	Limits     limits  `json:"limits"`
	Request    request `json:"request"`
}

type record struct {
	SourceID     string  `json:"source_id"`
	Name         string  `json:"name"`
	Category     string  `json:"category"`
	Lat          float64 `json:"lat"`
	Lng          float64 `json:"lng"`
	Address      string  `json:"address,omitempty"`
	Phone        string  `json:"phone,omitempty"`
	Website      string  `json:"website,omitempty"`
	OpeningHours map[string][]string `json:"opening_hours,omitempty"`
	Attribution  string  `json:"attribution,omitempty"`
	PlaceID      string  `json:"place_id,omitempty"`
	DataID       string  `json:"data_id,omitempty"`
	CID          string  `json:"cid,omitempty"`
	Link         string  `json:"link,omitempty"`
}

var (
	outMu    sync.Mutex
	enc      = json.NewEncoder(os.Stdout)
	mu       sync.Mutex
	chunkSeq int
	results  int
	errs     int
)

func send(v any) {
	outMu.Lock()
	defer outMu.Unlock()
	_ = enc.Encode(v)
}

type streamWriter struct {
	seedID  string
	ordinal int
}

func (w *streamWriter) Run(ctx context.Context, in <-chan scrapemate.Result) error {
	for {
		select {
		case <-ctx.Done():
			return nil
		case r, ok := <-in:
			if !ok {
				return nil
			}
			batch, _ := r.Data.([]*gmaps.Entry)
			recs := make([]record, 0, len(batch))
			for _, e := range batch {
				if e == nil {
					continue
				}
				recs = append(recs, record{
					SourceID: e.PlaceID, Name: e.Title, Category: e.Category,
					Lat: e.Latitude, Lng: e.Longtitude, Address: e.Address,
					Phone: e.Phone, Website: e.WebSite,
					OpeningHours: e.OpenHours, Attribution: "Google Maps",
					PlaceID: e.PlaceID, DataID: e.DataID, CID: e.Cid, Link: e.Link,
				})
			}
			mu.Lock()
			chunkSeq++
			seq := chunkSeq
			results += len(recs)
			mu.Unlock()
			send(map[string]any{
				"type": "chunk", "chunk_id": fmt.Sprintf("%s:%d", w.seedID, seq),
				"seed_id": w.seedID, "ordinal": w.ordinal, "records": recs,
				"terminal": true, "seq": seq,
			})
		}
	}
}

// instrumentedJob delegates to the real seed job and records a failed Process.
type instrumentedJob struct {
	scrapemate.IJob
	seedID  string
	ordinal int
	depth   int
}

func (j *instrumentedJob) Process(ctx context.Context, resp *scrapemate.Response) (any, []scrapemate.IJob, error) {
	data, next, err := j.IJob.Process(ctx, resp)
	if err != nil {
		mu.Lock()
		errs++
		mu.Unlock()
		send(map[string]any{"type": "classified_error", "seed_id": j.seedID,
			"ordinal": j.ordinal, "depth": j.depth, "job_id": j.IJob.GetID(),
			"class": classify(err), "detail": err.Error()})
	}
	// Pagination and place jobs are created by Process itself. Wrap them so a
	// failure in a child job also reaches the control channel instead of
	// vanishing, which was an open gap in Phase 2.
	wrapped := make([]scrapemate.IJob, 0, len(next))
	for _, child := range next {
		if child == nil {
			continue
		}
		if _, already := child.(*instrumentedJob); already {
			wrapped = append(wrapped, child)
			continue
		}
		wrapped = append(wrapped, &instrumentedJob{IJob: child, seedID: j.seedID,
			ordinal: j.ordinal, depth: j.depth + 1})
	}
	return data, wrapped, err
}

func classify(err error) string {
	msg := err.Error()
	switch {
	case strings.Contains(msg, "status code 500"):
		return "status code 500"
	case strings.Contains(msg, "status code 429"):
		return "status code 429"
	case strings.Contains(msg, "status code 403"):
		return "status code 403"
	case strings.Contains(msg, "context canceled"):
		return "cancelled"
	default:
		return "error"
	}
}

func main() {
	scanner := bufio.NewScanner(os.Stdin)
	scanner.Buffer(make([]byte, 1<<20), 1<<20)
	if !scanner.Scan() {
		fmt.Fprintln(os.Stderr, "worker: no handshake")
		os.Exit(2)
	}
	var hs handshake
	if err := json.Unmarshal(scanner.Bytes(), &hs); err != nil {
		fmt.Fprintln(os.Stderr, "worker: bad handshake:", err)
		os.Exit(2)
	}
	if hs.Type != "handshake" {
		fmt.Fprintln(os.Stderr, "worker: first frame must be handshake")
		os.Exit(2)
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	go func() {
		for scanner.Scan() {
			var frame map[string]any
			if json.Unmarshal(scanner.Bytes(), &frame) != nil {
				continue
			}
			if frame["type"] == "cancel" {
				cancel()
			}
		}
	}()

	send(map[string]any{"type": "handshake_ack", "protocol": hs.Protocol,
		"worker_version": "gosom-worker/1", "seeds": len(hs.Request.Queries)})

	cfg, err := scrapemateapp.NewConfig(
		[]scrapemate.ResultWriter{&streamWriter{seedID: hs.SeedID, ordinal: 0}},
		scrapemateapp.WithConcurrency(max(1, hs.Request.Concurrency)),
		scrapemateapp.WithExitOnInactivity(4*time.Second),
	)
	if err != nil {
		fmt.Fprintln(os.Stderr, "worker: config:", err)
		os.Exit(1)
	}
	app, err := scrapemateapp.NewScrapeMateApp(cfg)
	if err != nil {
		fmt.Fprintln(os.Stderr, "worker: app:", err)
		os.Exit(1)
	}

	input := strings.NewReader(strings.Join(hs.Request.Queries, "\n") + "\n")
	jobs, err := runner.CreateSeedJobs(true, hs.Request.Lang, input,
		max(1, hs.Request.MaxDepth), false, hs.Request.Geo, hs.Request.Zoom,
		hs.Request.Radius, deduper.New(), exiter.New(), false)
	if err != nil {
		send(map[string]any{"type": "classified_error", "seed_id": hs.SeedID,
			"ordinal": 0, "class": "plan_error", "detail": err.Error()})
		send(map[string]any{"type": "end_of_work", "seeds": 0, "results": 0, "errors": 1})
		return
	}

	wrapped := make([]scrapemate.IJob, 0, len(jobs))
	for i, j := range jobs {
		wrapped = append(wrapped, &instrumentedJob{IJob: j, seedID: hs.SeedID,
			ordinal: i, depth: 0})
	}

	start := time.Now()
	runErr := app.Start(ctx, wrapped...)
	elapsed := time.Since(start)

	mu.Lock()
	resultsN, errsN := results, errs
	mu.Unlock()
	out := map[string]any{"type": "end_of_work", "seeds": len(wrapped),
		"results": resultsN, "errors": errsN, "duration_ms": elapsed.Milliseconds()}
	if runErr != nil {
		out["error"] = runErr.Error()
	}
	send(out)
}
