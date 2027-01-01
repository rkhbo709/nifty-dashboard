#!/usr/bin/env python3
"""Verify multi-timeframe entry system implementation."""

import sys
import os

def verify_files():
    """Check all required files exist and are valid."""
    files = {
        'Service': 'app/services/multi_timeframe_signals.py',
        'Router': 'app/routers/intraday.py',
        'Market Data': 'app/services/market_data.py',
        'Example': 'examples/multi_timeframe_entry_example.py',
        'Guide': 'MULTI_TIMEFRAME_ENTRY_GUIDE.md',
        'API Reference': 'MULTI_TIMEFRAME_API_REFERENCE.md',
        'Summary': 'IMPLEMENTATION_SUMMARY.md'
    }
    
    print("MULTI-TIMEFRAME ENTRY SYSTEM - IMPLEMENTATION VERIFICATION")
    print("=" * 70)
    
    all_exist = True
    for name, path in files.items():
        exists = os.path.exists(path)
        status = "✓" if exists else "✗"
        print(f"{status} {name:20} {path}")
        all_exist = all_exist and exists
    
    return all_exist

def verify_imports():
    """Check all imports work."""
    print("\n" + "=" * 70)
    print("IMPORT VERIFICATION")
    print("=" * 70)
    
    try:
        import app.services.multi_timeframe_signals
        print("✓ app.services.multi_timeframe_signals")
    except Exception as e:
        print(f"✗ app.services.multi_timeframe_signals: {e}")
        return False
    
    try:
        import app.routers.intraday
        print("✓ app.routers.intraday")
    except Exception as e:
        print(f"✗ app.routers.intraday: {e}")
        return False
    
    try:
        import app.services.market_data
        print("✓ app.services.market_data")
    except Exception as e:
        print(f"✗ app.services.market_data: {e}")
        return False
    
    return True

def check_endpoint():
    """Verify endpoint exists in router."""
    print("\n" + "=" * 70)
    print("ENDPOINT VERIFICATION")
    print("=" * 70)
    
    with open('app/routers/intraday.py', 'r') as f:
        content = f.read()
    
    checks = {
        'Import multi_timeframe_signals': 'from app.services import' in content and 'multi_timeframe_signals' in content,
        'Endpoint decorator': '@router.get("/api/market-signals/multi-timeframe")' in content,
        'Function definition': 'def get_multi_timeframe_signals' in content,
        'Return statement': 'return multi_timeframe_signals.get_multi_timeframe_signals()' in content
    }
    
    for check, result in checks.items():
        print(f"{'✓' if result else '✗'} {check}")
    
    return all(checks.values())

def check_integration():
    """Verify market_data integration."""
    print("\n" + "=" * 70)
    print("MARKET DATA INTEGRATION VERIFICATION")
    print("=" * 70)
    
    with open('app/services/market_data.py', 'r') as f:
        content = f.read()
    
    checks = {
        'Import statement': 'from app.services import multi_timeframe_signals' in content,
        'Function call': 'multi_timeframe_signals.update_multi_timeframe_signals()' in content,
        'Error handling': 'except Exception as e:' in content and 'Failed to update multi-timeframe' in content
    }
    
    for check, result in checks.items():
        print(f"{'✓' if result else '✗'} {check}")
    
    return all(checks.values())

def main():
    print()
    files_ok = verify_files()
    imports_ok = verify_imports()
    endpoint_ok = check_endpoint()
    integration_ok = check_integration()
    
    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)
    
    checks = {
        'Files Created': files_ok,
        'Imports Valid': imports_ok,
        'Endpoint Added': endpoint_ok,
        'Integration Complete': integration_ok
    }
    
    for check, result in checks.items():
        print(f"{'✓' if result else '✗'} {check}")
    
    all_ok = all(checks.values())
    
    print("\n" + "=" * 70)
    if all_ok:
        print("✓ ALL CHECKS PASSED - READY FOR DEPLOYMENT")
    else:
        print("✗ SOME CHECKS FAILED - REVIEW ABOVE")
    print("=" * 70)
    
    return 0 if all_ok else 1

if __name__ == '__main__':
    sys.exit(main())
