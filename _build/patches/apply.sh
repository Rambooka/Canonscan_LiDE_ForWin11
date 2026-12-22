#!/bin/bash
# Run from the sane-backends source folder by build.sh. Makes the only changes
# to the SANE source, both in the LiDE 70 driver (canon_lide70), both needed
# on Windows. Safe to run again: each step checks whether it is already done.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
C=backend/canon_lide70-common.c

# 1. Accurate 1 ms waits. See the comment in the inserted file.
if ! grep -q short_wait_usec $C; then
  sed -i "/^#define MSEC /r $HERE/canon_lide70-short-wait.h" $C
  echo "patched: canon_lide70 short waits"
fi

# 2. A working cancel. The driver's sane_cancel() does nothing, so a scan
#    could only be stopped by ending scanimage, and that leaves the scanner's
#    controller stuck mid-scan until its USB cable is replugged. Now
#    sane_cancel() sets a flag, the read loop ends on it, and the code after
#    the loop sends the carriage home as usual.
if ! grep -q lide70_cancel_requested $C; then
  sed -i 's|^#define MSEC .*|&\n/* added by build.sh: set by sane_cancel() to end the read loop */\nstatic volatile int lide70_cancel_requested = 0;|' $C
  sed -i 's|^  while (status == SANE_STATUS_GOOD)$|  while (status == SANE_STATUS_GOOD \&\& !lide70_cancel_requested)|' $C
  sed -i 's|^  DBG (3, "sane_cancel: cancelling is unsupported in this backend\\n");|  lide70_cancel_requested = 1;	/* added by build.sh */|' backend/canon_lide70.c
  grep -q 'GOOD && !lide70_cancel_requested' $C
  grep -q 'lide70_cancel_requested = 1' backend/canon_lide70.c
  echo "patched: canon_lide70 cancel"
fi
