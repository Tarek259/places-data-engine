"""Entry point for the frozen macOS app bundle."""
from places_data_engine.desktop import main

if __name__ == "__main__":
    raise SystemExit(main())
