from fastapi import APIRouter

from app.services import options_scanner

router = APIRouter()


@router.get("/api/options-scanner/nifty")
def scan_nifty():
    """Scan NIFTY options for entry setup."""
    return options_scanner.scan_nifty_options()


@router.get("/api/options-scanner/banknifty")
def scan_banknifty():
    """Scan BANKNIFTY options for entry setup."""
    return options_scanner.scan_banknifty_options()


@router.get("/api/options-scanner/all")
def scan_all():
    """Scan all index options."""
    return options_scanner.scan_all_options()
