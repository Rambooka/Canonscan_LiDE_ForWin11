# CanoScan LiDE for Windows 11

<img src="assets/canoscan.png" width="96" align="right" alt="">

A scanning app for old Canon CanoScan LiDE flatbed scanners that have no
64-bit Windows driver. It uses the WinUSB driver built into Windows and the
open-source SANE scanner drivers, so nothing has to be downloaded or signed.

Tested with the **LiDE 20** and the **LiDE 70**. Sixteen more models (LiDE
25, 30, 35/40/50, 60, 80, 90, 100, 110, 120, 200, 210, 220, 600, 700F, N650U
and N1220U) use the same drivers and are in the scanner list, untried.

## What it does

- Preview the glass, drag out the area to scan, and watch the scan appear
  as the carriage moves
- 75 to 1200 dpi in colour, gray or black & white, with time remaining and
  a Stop button
- Several pages into one PDF, or PNG / JPEG / TIFF. PDFs are searchable:
  the text on the page can be found, selected and copied
- One-click profiles, each a button with a short note on the **One click**
  tab (and in the One click menu): every photo on the glass to its own JPEG, a document
  to a searchable PDF, a photocopy (scan and print), scan to the clipboard,
  and your own; files are named automatically
- Zoom in to the pixels, drag to move around, hold Compare to see the scan
  as it came
- Split several photos on the glass into separate pages, straighten, crop,
  rotate, brightness / contrast, negative colours
- Pale items on the white lid (photo-booth strips, cards, prints with a
  white border) are found by the faint shadow at the edge of their paper,
  so they come out whole and level, not cut down to their dark parts
- Photo strip (the Photo strip box on the Scan tab, or Tools > Cut page
  into its pictures): one print with several pictures on it, such as a
  photo-booth strip or a sheet of passport photos, is cut into one page per
  picture, at the bare paper between them
- Stitch several overlapping scans of a poster or large photo into one
  picture
- Book mode (the Book box on the Scan tab, or One click > Book): an open
  book is found by its binding and cut into two pages, turned upright and
  put in reading order, whichever way the book lies on the glass
- ID card mode (One click > ID card): scan one side, turn the card over,
  scan the other, and both sides come out on one page at their true size
- Repair old photos: fix faded or red-tinted colours, remove dust and
  scratches, paint over an object to remove it (optionally with an AI
  model that runs on your PC), fix red eyes, click something white to
  balance the colours
- Clean up: remove the dot pattern of printed pictures, reduce noise,
  whiten paper and remove show-through, remove punch holes, skip blank
  pages
- Read text (Windows' own OCR), print, e-mail, copy to the clipboard, open
  in another program
- Scanner options (the Options... button on the Scan tab), as far as the
  scanner's driver has them: 16-bit depth (48-bit colour) with the
  original saved as a 16-bit TIFF or PNG, a drop-out colour for gray and
  black & white scans, brightness / contrast / gamma done by the driver,
  black & white decided by the scanner itself, the film unit of models
  that have one, 2400 and 4800 dpi for small areas, and a colour profile
  (sRGB or your own .icc file) in the saved files
- A Find button that picks the connected scanner, and an Install driver
  button that puts WinUSB on it
- A scanner in the network, the first entry of the scanner list: one shared
  by [AirSane](https://github.com/SimulPiscator/AirSane) on a NAS or a
  Raspberry Pi (or any eSCL / AirScan scanner) is found by itself and needs
  no driver on the PC. Tried with AirSane on a NAS sharing a LiDE 70

## Getting started

1. Install [Python 3](https://www.python.org/downloads/).
2. Double-click `setup.bat`. It creates a `.venv` folder here and installs
   the packages the app needs (Pillow, numpy and OpenCV) into it. Or install
   them yourself: `pip install -r requirements.txt`.
3. Plug the scanner into a USB port on the back of the PC.
4. Double-click `CanoScan.bat` (or run `python canoscan.py`).
5. Press **Install driver** once and approve the Windows prompt. This has to
   be repeated if the scanner is moved to another USB port.
6. Press **Preview**, pick the area, press **Scan**.

`python canoscan.py --demo` opens the window with a simulated scanner.
`python canoscan.py --help` lists the command-line options.

To get one file that runs on a PC without Python, run `build_exe.bat`: it
makes `dist\CanoScan.exe` (about 90 MB).

## More

[CLAUDE.md](CLAUDE.md) has the details: how it works, the supported
scanners, installing the WinUSB driver by hand (with pictures), test
results, USB troubleshooting and how the driver is rebuilt.

The scanner driver in `sane/bin` is SANE's `scanimage` and its runtime
libraries; their versions, licences and sources are listed in
[sane/README.md](sane/README.md).
