"""Compatibility entry point for the read-only discovery scanner."""

from .discovery import (
    PREFILTER_SLACK, _fill, evaluate_event, main, maker_watchlist,
    neg_risk_candidates, num, report, save, scan_once, tradable,
)


if __name__ == "__main__":
    main()
