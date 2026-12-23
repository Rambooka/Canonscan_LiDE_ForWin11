"""Double-click to open the CanoScan scanning window (no console).

Also the start of the packaged CanoScan.exe, which has to be able to do
everything by itself: with --winusb it is the driver installer (the window
starts it that way, as administrator), with other arguments the command
line of canoscan.py.
"""
import sys

if sys.argv[1:2] == ["--winusb"]:
    del sys.argv[1]
    import winusb_setup
    sys.exit(winusb_setup.main())

import canoscan

if len(sys.argv) > 1:
    try:
        canoscan.main()
    except canoscan.ScanError as e:
        sys.exit(f"error: {e}")
else:
    canoscan.run_gui()
