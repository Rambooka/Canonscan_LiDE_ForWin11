# CanoScan LiDE scanners on Windows 11

A scanning app for old Canon CanoScan LiDE flatbeds that Canon never shipped a
64-bit Windows driver for. It was written for the LiDE 20 (USB `04A9:220D`),
then extended to the LiDE 70 (`04A9:2225`) and to the rest of the LiDE family
that SANE has drivers for (see [Supported scanners](#supported-scanners)).

## How it works

There is no kernel driver. The stack is:

1. **WinUSB** (built into Windows) is bound to the scanner, so user-mode
   programs can talk to it. This is needed once per scanner and USB port; see
   [Installing the WinUSB driver](#installing-the-winusb-driver).
2. **SANE backends** (the open-source scanner drivers; `plustek` for the
   LiDE 20's LM983x chip, `canon_lide70` for the LiDE 70, and so on) are
   compiled for Windows with Cygwin, as one `scanimage.exe` with the backends
   and libusb linked in statically. libusb reaches the scanner through WinUSB.
3. **`canoscan.py`** runs `scanimage.exe`, reads the PNM it produces, and
   saves PDF, PNG, JPEG or TIFF with Pillow. It is also the CLI.
   **`canoscan_gui.py`** is the Tkinter window on top of it.

## Layout

| Path | What it is |
| --- | --- |
| `canoscan.py` | Scanner wrapper (`scan`), image helpers, saving, CLI (`main`) |
| `canoscan_gui.py` | The window (`ScannerApp`, `Page`) |
| `CanoScan.pyw` | Double-click launcher (no console window), with the system's Python. Also the start of the packaged `CanoScan.exe` |
| `CanoScan.bat` | The same, but with the `.venv` environment when `setup.bat` has made one |
| `requirements.txt`, `setup.bat` | The Python packages the app needs (Pillow, numpy, and OpenCV for removing objects), and a script that creates `.venv` and installs them |
| `app_paths.py` | Where the app's files are, run from source or packaged as `CanoScan.exe` |
| `build_exe.bat` | Packs everything into one file, `dist\CanoScan.exe` (PyInstaller) |
| `models/` | The AI model for removing objects, 88 MB, downloaded on request. Not in git |
| `repair.py` | Repairs on the **Repair** and **Clean** tabs: colour cast, white point, dust and scratches, removing an object, red eyes, print dots, noise, paper whitening, punch holes, blank-page check (`--fix-colour`, `--dust`) |
| `stitch.py` | Joins overlapping scans of a large original into one picture (the **Stitch pages into one** button, `--stitch`) |
| `book.py` | Book mode (finds the binding of an open book and cuts the scan into two pages; the **Book** box, `--book`) and ID card mode (both sides of a card on one page; **One click > ID card**, `--id-card`) |
| `scanner_models.py` | The list of supported scanners: USB id, name, SANE backend; and the network scanner, the list's first entry |
| `escl.py` | Scanners in the network (AirSane, eSCL): finding them by mDNS, what they can do, scanning over HTTP. Python's own modules only |
| `scan_extras.py` | Read text (Windows' own OCR), searchable PDFs, copy to the clipboard, new e-mail with the pages attached, open a page in another program |
| `winusb_setup.py` | Installs Windows' WinUSB driver on the connected scanners (the window's **Install driver** button) |
| `ni_mdns.py` | Turns the "NI mDNS Responder" service of National Instruments software off and on again (the last two items of the **Tools** menu) |
| `sane/bin/` | `scanimage.exe`, `cygwin1.dll`, the C++ runtime DLLs the `genesys` backend needs, and Cygwin's `kill.exe` (the Stop button) |
| `sane/etc/sane.d/` | SANE config (`dll.conf` and one `.conf` per backend) |
| `sane/home/` | `HOME` for `scanimage` (plustek's files), the window's `settings.json`, `caps.json` (what each scanner's driver reported: glass, resolutions, options) and `timings.json` (how long scans took, for the time-left display) |
| `sane/tmp/` | `/tmp` for `scanimage`: the `canon_lide70` backend spools each scan there |
| `Log/` | `canoscan.log` (one line per scan), driver traces, driver dumps |
| `Log/usb-investigation/` | Traces kept from the USB dropout hunt (see below) |
| `Log/selftest/` | Thumbnails written by `tests/scan_all_dpi.py` |
| `tests/scan_all_dpi.py` | Scans the whole glass at every dpi through `scan()` and prints a summary |
| `tests/driver_options_test.py` | The scanner options and the 16-bit / colour-profile files, against `tests/fake_scanimage.py`, a stand-in for `scanimage`; no scanner needed |
| `tests/escl_test.py` | The network scanner, against a stand-in for AirSane in the same process; no scanner and no network needed |
| `tests/book_test.py` | Book mode and ID card mode on drawn spreads and cards; no scanner needed |
| `tests/split_test.py` | "Split into separate items" on drawn scans, above all pale items on the white lid; no scanner needed |
| `tests/frames_test.py` | "Photo strip" on drawn strips and sheets: one print cut into the pictures on it; no scanner needed |
| `docs/images/` | Screenshots used in this file |
| `assets/` | The app icon (`canoscan.ico`, `canoscan.png`) and `make_icon.py`, which draws it |
| `README.md`, `sane/README.md` | Short introduction for GitHub; versions, licences and sources of the bundled driver files |
| `_build/` | Private Cygwin install, downloads, and SANE build tree. Not in git, except `build.sh` and `patches/` |
| `_build/patches/` | The two small fixes the build makes to SANE's LiDE 70 driver |

## Supported scanners

The window has a scanner drop-down and a **Find** button next to it. Find
asks Windows which supported scanner is plugged in and switches to it (it
also runs once when the window opens). The drop-down lists every model in
`scanner_models.py`, for choosing by hand.

| Scanner | SANE backend | State |
| --- | --- | --- |
| LiDE 20 (also N670U, N676U) | `plustek` | **Tested here** |
| LiDE 70 | `canon_lide70` | **Tested here** |
| LiDE 25, LiDE 30 (N1240U), N650U/N656U, N1220U | `plustek` | Not tried |
| LiDE 600 / 600F (no film unit) | `canon_lide70` | Not tried |
| LiDE 35/40/50, 60, 80, 90, 100, 110, 120, 200, 210, 220, 700F | `genesys` | Not tried |

LiDE 70, whole glass in colour, three passes at each resolution through
`tests/scan_all_dpi.py --scanner lide70` (December 2026, with the two driver
fixes in `_build/patches/`): **15 of 15**.

| Resolution | Picture | Time per scan |
| --- | --- | --- |
| 75 dpi | 637 x 876 | 14 to 18 s |
| 150 dpi | 1275 x 1753 | 21 s |
| 300 dpi | 2551 x 3507 | 41 s |
| 600 dpi | 5102 x 7015 | 42 s |
| 1200 dpi | 10204 x 14031 | 513 s (8.5 minutes) |

Before the timing fix, 600 dpi took 170 s and whole-glass 1200 dpi failed
every time after about 30 s (areas up to 100 mm wide worked). Also checked
on the LiDE 70: Stop during 300, 600 and 1200 dpi scans (the scan ends
within a few seconds and the next scan works), gray and black & white
scans, odd-sized areas, the live picture, and a first-time WinUSB install.

LiDE 20, re-checked the same day with the three-driver `scanimage.exe`:
whole glass in colour, two passes at each of its seven resolutions:
**14 of 14** (49 s at 75 dpi, 103 s at 300 dpi, 158 s at 600 dpi, 287 s at
1200 dpi, the same times as before the rebuild; these are whole cycles
including the bar's return, the picture itself is ready about 17 s sooner). Also checked: the live
picture (its last frame equals the finished scan), Stop mid-scan and during
warm-up (ends within 5 s, next scan works), gray and black & white scans,
odd-sized areas.

Not tried on either scanner: E-mail and Open were only run with stand-ins,
so that no mail or picture window popped up during the tests.

"Not tried" means: the model is in SANE's supported list, its driver is
compiled into our `scanimage.exe`, and the app handles it through the same
code as the tested ones, but nobody has plugged one in. The first time such a
scanner is found, the app asks its driver for the glass size and resolutions.
Expect to have to add its "scanner was lost" messages (`Scanner.errors`) and
maybe a quirk or two.

Left out: the LiDE 300 and 400. Their backend (`pixma`) needs libjpeg, which
the private Cygwin does not have, and Canon still ships Windows drivers for
them.

To add a model: add a row to `scanner_models.py` (the USB product id is in
SANE's `doc/descriptions/<backend>.desc`), and if it needs a backend that is
not built yet, add that to `BACKENDS` in `build.sh` and rebuild.

Each scanner needs the WinUSB driver once per USB port (the **Install
driver** button does every connected supported scanner in one go).

### A scanner in the network (AirSane)

The first entry of the drop-down, **Network scanner (AirSane)**, is a
scanner that is not on this PC at all: a USB scanner shared by
[AirSane](https://github.com/SimulPiscator/AirSane) on a NAS or a Raspberry
Pi, or any scanner that speaks eSCL ("AirScan") itself. It needs no WinUSB
driver and no `scanimage`: `escl.py` talks to it over HTTP.

- **Finding it.** Choosing the entry, or **Find** with nothing on USB, sends
  an mDNS question for `_uscan._tcp` on every network of the PC and takes
  the first scanner that answers (`escl.discover()`, 2.5 s). If none
  answers, the window asks for the address (`192.168.1.50:8090`; `/eSCL` is
  added). The address and what the scanner said it can do are kept in
  `caps.json` under `airsane`, and that address is tried first next time. A
  scan that finds nobody at the address looks around once more (the box may
  have a new address from DHCP).
- **What it can do** comes from its `ScannerCapabilities` file
  (`cs.connect_network()`): glass size, resolutions, colour modes, file
  types. A glass only; a sheet feeder is not supported.
- **A scan** (`cs._scan_network()`, called by `scan()` for a model with
  `network` set) posts a job, fetches `NextDocument` and deletes the job.
  The picture is asked for as PNG, so every pixel is as the scanner read it;
  as JPEG only if the scanner has no PNG. Progress is read from the PNG as
  it arrives (`escl._PngRows` counts its rows). There is no live picture on
  the glass, and nothing shows before the first data: a driver that spools
  (the LiDE 70's) sends the picture in one go at the end.
- **Stop** deletes the job, on which AirSane cancels the scan and parks the
  bar; nothing is ended by force.
- **Scanner options**: black & white by the scanner if it has a
  `BlackAndWhite1` mode, and the drop-out colour (done by the app from a
  colour scan). Depth, brightness, contrast, gamma and film are not offered.
- **Not supported**: `_uscans._tcp` (eSCL over HTTPS) is not looked for;
  an `https://` address can be typed and must have a certificate Windows
  trusts. Several network scanners: the first to answer wins, another one
  only by typing its address.
- **State: tested and working with one real AirSane** (0.4.9 on a NAS
  sharing a LiDE 70, December 2026), as PNG throughout.
  - From the window, by the owner (29 December 2026): the scanner was found,
    **Preview** (75 dpi colour, whole glass, 14 s) and **Scan** (300 dpi
    colour, a dragged area of 203.9 x 232.4 mm, 103 s) both worked, and
    Split with Straighten made two pages of the two photo strips on the
    glass.
  - From the command line: finding it, 75 dpi colour, 300 dpi colour A4
    (85 s) and 150 dpi gray A4 (18 s).
  - Still tried only against the stand-in of `tests/escl_test.py`: JPEG,
    Stop and B&W.
- **AirSane that dies at the first scan** ("Remote end closed connection",
  then nothing on its port until it is restarted): seen on that NAS, whose
  system uses musl. AirSane scans in a thread, musl gives a thread 128 KB of
  stack, and the canon_lide70 driver puts a 256 KB buffer on it. It is the
  NAS's fault, not the app's; there the cure was a 2 MB thread stack size in
  the `PT_GNU_STACK` header of `airsaned` (link with
  `-Wl,-z,stack-size=2097152`). The same scanner worked all along through
  `scanimage` on the NAS, which scans on the main thread.
- **Windows itself does not find the scanner** (Settings > Printers &
  scanners > Add device shows nothing, the NAS's `.local` name does not resolve)
  although the app does: seen on this PC with the "NI mDNS Responder"
  service of National Instruments software (`nimDNSResponder`). It takes
  UDP 5353 on the PC's network address, and Windows' own mDNS then gets no
  answers. The app is not affected: `escl.discover()` asks from a port of
  its own. **Tools > Turn off NI mDNS Responder** stops the service and
  sets it to Disabled, **Turn NI mDNS Responder back on** sets it to
  Automatic and starts it (`ni_mdns.py`, PowerShell through the Windows
  permission prompt; `python ni_mdns.py` shows the state). With the service
  off, Windows found and added the scanner at once (29 December 2026).
  Turning it back on from the menu has not been tried.

## Running

```powershell
.\setup.bat                        # once: make .venv and install Pillow, numpy and OpenCV into it
.\CanoScan.bat                     # the window, using .venv if it exists
.\build_exe.bat                    # pack it all into dist\CanoScan.exe (see "The packaged app")
python canoscan.py                 # GUI
python canoscan.py --demo          # GUI with a simulated scanner (no hardware)
python canoscan.py --find          # supported scanners plugged in now, whether they have a driver, and scanners shared in the network
python canoscan.py --list          # list scanners SANE can see
python canoscan.py --about         # what this copy is made of, and whether each part works (also the AI model)
python canoscan.py --scanner lide70 --out scan.png   # name the scanner (default: the one plugged in)
python canoscan.py --scanner airsane --out scan.png  # the scanner shared in the network (AirSane)
python canoscan.py --address 192.168.1.50:8090 --out scan.png   # the same, at this address
python canoscan.py --out scan.pdf --dpi 300 --mode color --area 0,0,210,297
python canoscan.py --out photos.png --split --straighten   # one file per item on the glass, levelled
python canoscan.py --out strip.jpg --split --straighten --frames   # a photo-booth strip: one file per picture on it
python canoscan.py --out page.pdf --autocrop               # crop to what lies on the glass
python canoscan.py --out poster.png --pages 4 --stitch     # a large original scanned in 4 overlapping parts
python canoscan.py --out neg.png --negative                # inverted colours
python canoscan.py --out book.pdf --book --pages 10 --mode gray   # an open book: two pages per scan, cut at the binding
python canoscan.py --out id.pdf --id-card                  # both sides of a card on one page (asks you to turn it over)
python canoscan.py --out old.png --fix-colour --dust        # restore a faded photo, remove dust and scratches
python canoscan.py --out deep.tif --depth 16               # the scanner's full depth, saved as it came (48-bit TIFF or PNG)
python canoscan.py --out form.png --mode gray --filter red # drop-out colour: red ink disappears
python canoscan.py --out t.png --mode lineart --bw-threshold 60   # black & white decided by the scanner, at 60 %
python canoscan.py --out p.png --gamma 1.8 --brightness 10 --contrast 5   # tone done by the driver
python canoscan.py --out film.png --source "Transparency Adapter"         # film unit (LiDE 700F)
python canoscan.py --out s.png --dpi 2400 --high-dpi --area 0,0,40,40      # above 1200 dpi, small areas
python canoscan.py --out c.jpg --icc srgb                  # colour profile in the file (or --icc my.icc [--icc-convert])
python canoscan.py --debug ...     # also write a full driver trace per scan to Log/
python winusb_setup.py --check     # which driver the scanner has now, and what would be installed
python winusb_setup.py --install   # install WinUSB for the scanner (asks for administrator rights)
```

Needs Python 3 with Pillow; numpy for stitching and repairs; OpenCV
(`opencv-python-headless`) for removing objects and punch holes
(`requirements.txt`).
Tkinter ships with Python.

## Things to know before changing code

- **Scan area is in millimetres**, as `(left, top, width, height)`, measured
  from the glass's origin corner. The glass size belongs to the scanner model
  (`Scanner.bed`: 215 x 297 mm on the LiDE 20, 216 x 297 on the LiDE 70);
  `BED_W`/`BED_H` are only the default.
- **A scanner model is a `Scanner` object** in `canoscan.MODELS`, built from
  `scanner_models.py`: name, USB id, SANE backend, glass size, resolutions,
  and the driver messages that mean the scanner was lost. `scan(..., model=)`
  takes one; with `None` it uses the scanner that is plugged in
  (`pick_scanner()`), or with nothing on USB the one in the network. The
  window keeps the chosen one in `self.model`. `MODELS["airsane"]` is the
  network scanner (`model.network`): it has no USB id and no SANE backend,
  so code that runs `scanimage` or asks Windows must leave it out.
- **Finding scanners asks Windows, not SANE** (`find_scanners()`, through
  `winusb_setup.scanners()`): it is instant and also sees a scanner that has
  no WinUSB driver yet, which SANE cannot.
- **Glass size, resolutions and the driver's options come from the driver**
  (`read_caps()` parses `scanimage -A`; `parse_options()` reads the option
  list) and are remembered in `sane/home/caps.json`. Every scanner is asked
  once, the tested ones too: their built-in glass and dpi values are the
  same, but the option list is only known from the driver.
- **Scanner options are capability-driven** (`can(model, what)`,
  `driver_args()`, the Options... dialog `scanner_options()`): a setting the
  driver does not list is greyed out in the dialog and left out of the
  command (the log says so). What each driver has, from its source and, for
  the LiDE 70, from the scanner itself:

  | | LiDE 70 (`canon_lide70`) | LiDE 20 etc. (`plustek`) | LiDE 35 to 700F (`genesys`) |
  |---|---|---|---|
  | Depth above 8 bits | no | 14 bits | 16 bits |
  | Drop-out colour | by the app | by the app | by the driver (`--color-filter`) |
  | Brightness, contrast | no | yes | yes |
  | Gamma table | no | 4096 entries, 0..255 | 256 entries, 0..65535 |
  | Black & white by the scanner | yes, with `--threshold` | yes, no level | no (the driver has no Lineart) |
  | Film source | no | no | LiDE 700F |
  | Above 1200 dpi | no | no | models that list 2400 / 4800 |

  Only the LiDE 70 column was tried on hardware (black & white with its
  level, and the drop-out colour). The other two were tried against a
  stand-in for `scanimage` that enforces the same rules (order, switched-off
  options, table sizes), not on a scanner.
- **The order of scanimage's options matters.** It sets them one by one, and
  what a driver offers changes as it goes: `--source` comes before `--mode`,
  `--depth` and `--color-filter` after it, `--custom-gamma=yes` before the
  tables. In colour the drivers take the red, green and blue tables and
  switch the gray one off; setting a switched-off option ends scanimage
  with an error, so `driver_args()` passes only the tables in use.
- **A drop-out colour the driver lacks is made by the app**: `scan()` scans
  in colour and keeps that one channel. That is the same light the driver
  would have used, at three times the data.
- **16-bit scans keep two pictures.** `scan()` returns the 8-bit picture
  (the top half of each value) with the full data as a numpy array in its
  `deep` attribute; the window keeps it as `Page.deep` (not when a scan is
  split into items), the scan as it came,
  like `Page.original`. Every tool works on the 8-bit picture. `save_deep()`
  writes the array as TIFF or PNG by hand, because Pillow cannot write
  48-bit colour. The CLI's `--depth 16` saves just that file.
- **Black & white has two ways.** The default scans gray and cuts it in the
  app (the Threshold slider on the Adjust tab still works afterwards). With
  "Let the scanner decide" the driver's Lineart mode is used and the page
  arrives as two levels; the LiDE 70's `--threshold` is the level in
  percent, and a higher level makes more of the page black. The spool-file
  progress of the LiDE 70 is not used for that mode (one bit per pixel), so
  the live picture arrives in one piece at the end.
- **Resolutions above 1200 dpi are off until switched on** (Options...,
  `allow_high_dpi()`, `--high-dpi`), and one scan is limited to 700 MB of
  picture (`MAX_SCAN_BYTES`): a full page at 2400 dpi would be 1.7 GB.
  `Scanner.dpis` is the list on offer, `all_dpis` everything the driver has.
- **A film source has its own, smaller area.** `use_source()` asks the
  driver for it once (`scanimage --source X -A`), keeps it in `caps.json`
  and makes it `model.bed`; `model.glass` holds the glass meanwhile. The
  preview is dropped when the source changes.
- **Colour profiles** (`set_icc()`, `managed()`): none by default, sRGB, or
  an .icc file. The profile is embedded in PNG, JPEG and TIFF files (colour
  pages only; PDFs carry none). With "Translate colours to sRGB" the pixels
  are converted from the file's profile and sRGB is embedded; 16-bit
  originals are never converted.
- **`SANE_CONFIG_DIR` must be a Cygwin path** (`/cygdrive/d/...`). SANE splits
  that variable on `:`, so a `D:\...` path breaks. `cygpath()` in
  `canoscan.py` does the conversion.
- **SANE device names look like `plustek:libusb:BBB:DDD`.** The numbers
  change whenever the scanner re-attaches, so the app passes only the backend
  (`-d plustek`, `-d canon_lide70`), which means "the first scanner this
  driver finds". Two scanners that share a backend cannot be told apart.
- **Scans are slow to start.** Each `scanimage` run warms up and calibrates
  first: a 75 dpi full-bed preview takes about 50 seconds, a small area
  20 to 40.
- **Keep the project root clean.** Everything the app or driver writes goes
  to `Log/`: `scanimage` runs with `Log/` as its working directory because
  the driver drops calibration dumps there at high debug levels.
- **A scan that loses the scanner still exits with 0.** The driver pads the
  rest of the image with black. `scan()` therefore runs the driver at debug
  level 1 and treats its error lines (`Scanner.errors`) as a failed scan. Do
  not remove that check. Models nobody tried here have no such list yet.
- **Black & white is a gray scan plus a threshold** (in `scan()` for the CLI,
  per page with a slider in the window). The scanner's own 1-bit mode was
  the least reliable mode on this PC.
- **Tiny scans are enlarged and cropped** (`_scan_area`): the driver waits
  for the scanner to buffer a couple of kB before reading, so a scan smaller
  than that never starts.
- **In the window, a page keeps its untouched scan** (`Page.img`) plus a
  dict of adjustments (`Page.adj`); `Page.render()` applies them for the
  screen and for saving. Only rotate, flip and crop change `Page.img`.
- **Auto-select and Split need a uniform background** (lid closed, or lid
  open in a dark room). `_bg_model()` takes the background colour from the
  most uniform edge of the image.
- **Use `--demo` to test GUI changes.** `demo_scan()` has the same signature
  as `scan()` and needs no scanner or driver.
- **Straighten** (`deskew_angle`, up to 45 degrees). A small tilt (up to
  `SMALL_TILT`, 8 degrees) is read from the lines in the picture itself:
  text lines, the item's edges. A larger one, a photo laid down askew, is
  read from the item's outline against the empty glass only (the edges of
  `_content_mask`), because what is inside a photo has lines at any angle.
  A small tilt goes to the Angle slider and the page keeps its size
  (Reset undoes it). A large one turns the picture itself and lets it
  grow, so no corner of the item is lost (`rotate_fine(..., expand=True)`;
  Undo takes it back), and **Crop to item** then trims the border.
  `straighten()` does the same for "Straighten automatically" and
  `--straighten`.
- **What counts as empty glass** (`_bg_model`) spans every edge of the
  scan that is plain. The LiDE 70's glass scans white at the top and
  pink towards the bottom; with one colour only, half the glass counted
  as part of the item, and Straighten, Crop to item and Auto-select went
  wrong on it. Tested on made-up scans with such a tint, not yet on a
  real one.
- **Preview is a full-bed 75 dpi scan in the chosen scan type**
  (`start_preview`): colour for Color, gray for Gray and Black & white.
  Black & white is cut from the gray preview at the level a scan uses
  (`BW_THRESHOLD`), as is the live picture of a black & white scan. The
  scan is kept as it came (`preview_raw`); `_show_preview` makes the
  picture on the glass from it, and `_on_mode` redoes that when the Mode
  box or a document-type button changes the type, so no new preview is
  needed, except to get colour after a gray preview (the status line says
  so). Tested with the simulated scanner only. `detect_content()` (the
  Auto-select button) works on the kept scan, not on the black & white
  picture.
- **Never kill `scanimage.exe` mid-scan.** On the LiDE 20 it leaves the
  carriage parked mid-bed with the lamp on. On the LiDE 70 it is worse: a
  1200 dpi scan ended by force left the scanner's controller stuck (every
  later scan failed with USB write timeouts) until the cable was replugged.
- **Stop sends one SIGINT** (`_interrupt()`, with Cygwin's `kill.exe -INT
  -W <pid>`) and then waits for `scanimage` to exit by itself, however long
  that takes. `scanimage` calls the driver's `sane_cancel()` on the first
  SIGINT and quits on the spot on a second one, so never send two.
- **Time left** (`_work(timed=True)` in the window): once image data flows,
  its rate gives the remaining time. Before that (warm-up, calibration, or
  the LiDE 70's driver, which delivers the whole scan at the end) it comes
  from earlier scans: `estimate_time()` reads `sane/home/timings.json`,
  which `scan()` updates after every scan, and falls back to `SEED_TIMES`.
- **The scan shows on the glass while it runs.** `scan(live=...)` gets a
  small picture of the part scanned so far a few times a second (`_Live`
  builds it, `_follow()` reads the rows). The rows come from the file
  `scanimage` is writing, or, for a driver in `SPOOLING`, from the driver's
  own spool file in `sane/tmp`. That file is raw rows without a header, so
  `_spool_size()` repeats the driver's arithmetic for the picture's width
  and height; if it is ever wrong the live picture is sheared and
  `canoscan.log` gets an "expected ... from the spool file" line. For those
  drivers the spool file is also the progress: `scanimage`'s own percentage
  only runs while the finished picture is handed over.
- **Pale items on the white lid** (`_sheets()` in `canoscan.py`). A
  photo-booth strip, a business card or a print with a white border shows
  only its dark parts against the lid: the paper itself looks like empty
  glass, so "Split into separate items" used to cut one strip into two
  files with the pale ends missing. What gives the paper away is the thin
  shadow along its edges (20 to 35 gray levels on the LiDE 70, often on two
  sides only). `_sheets()` finds long, thin, straight, faint lines that
  run over empty glass (a black-hat filter, then Hough lines at about
  100 dpi); a line with something lying beside it within 12 mm, on one side
  only, is an edge of a paper. The paper is the rectangle along that line
  around the other edges square or parallel to it and whatever lies on it;
  `_cut_sheet()` turns it level by the line's own angle. Things to know:
  - A line darker than 80 levels is taken for a printed rule, not a shadow,
    so ruled documents are split as before.
  - Two edges meeting at a corner are stronger evidence: the print may
    then start up to 30 mm in.
  - Where only one edge shows, the paper is taken as far as its print
    goes, plus 1.5 mm. With no edge showing at all nothing has changed:
    the dark parts only.
  - `split_items()`, `find_items()`, Auto-select (`detect_content()`) and
    the ID card (`book.card_item()`) all use it. Pass the scan's `dpi`
    where it is known; without it the long side is taken for 297 mm.
  - Needs OpenCV; without it pale items are found as before.
  - `tests/split_test.py` draws the cases.
- **Photo strip** (`find_frames()` / `split_frames()` in `canoscan.py`; the
  **Photo strip** box, Tools > "Cut page into its pictures", `--frames`,
  `"frames"` in a profile). "Split into separate items" parts pieces of
  paper; this parts the pictures printed on one piece. It runs on each item
  after splitting and straightening, so tick those too for a strip that
  lies askew. How it works: at about 200 dpi, everything that is not the
  paper's colour is print; a band of bare paper at least 1 mm wide that
  runs right across parts two pictures; the item is cut at its widest band
  and each piece again (so a grid of passport photos works). Things to
  know:
  - The paper's colour is the median of the item's rim, plus or minus 32
    levels. Not the most uniform edge, as elsewhere: the pictures may reach
    close to the rim. The 32 levels take in the LiDE 70's pink cast.
  - A piece narrower than 12 mm is a caption. It joins a drawing within
    5 mm (the writing beside a logo) and is left out beside a solid picture
    (the booth's name next to a photo), so the photos come out clean.
  - Each picture keeps 0.5 mm of paper around it. Nothing turns a picture
    upright.
  - Fewer than two pictures, or more than 40 pieces (a page of text): the
    item is kept whole and the status line says so.
  - Pillow only, no OpenCV. `tests/frames_test.py` draws the cases.
- **Book mode** (`book.py`): `find_binding()` takes, for every column and
  every row of the scan, the brighter part of it (the 85th percentile). On a
  page that is the paper between the lines, however dense the text; in the
  binding the whole column is dark, as a shadow or, on a flat magazine, as
  a thin line. The deepest valley in the middle 30 to 70 % wins, and the
  direction an open book is longer in counts 1.5 times. The plain middle
  value does not work: text columns are dark in more than half their rows.
  A valley under 7 gray levels is "no binding": the scan is cut in the
  middle and the status line says so. `trim_dark()` first takes off the
  dark surround an open lid leaves, only strips that are dark all along.
- **Which way up the pages are is read from the text.** A book usually lies
  sideways on an A4 glass, and the two halves then need a quarter turn one
  way or the other. `upright()` gives one half to Windows' text recognition
  both ways and takes the one that reads (about a second per spread);
  `arrange()` turns the halves and puts them in reading order (turned by 90
  or 180 the second half is the first page). Without text, or without text
  recognition, the window uses the turn of the last spread, and says so the
  first time. Right-to-left books: `arrange(..., right_to_left=True)`; the
  window has no switch for it yet.
- **ID card mode** (`book.py`, `scan_id_card()` in the window): each side is
  a scan of the top 130 mm of the glass at 300 dpi, so the card can lie
  anywhere near the top. `card_item()` takes the card by the edges of its
  paper where they show (see pale items above). Otherwise it levels the
  whole scan before cutting the card out, not the cut-out: around a tight
  cut-out there is no glass left, and a plain, pale card is then taken for
  glass (`split_items()` still levels the cut-out, so a plain card whose
  edges cast no shadow can come out too small there). `id_page()` puts the sides on
  an A4 page at true size, 12 mm apart.
- **Stitching** (`stitch.py`) places each part on the picture so far in
  three steps: a coarse search over every quarter turn and every degree from
  -5 to +5 using phase correlation on small copies, a finer search over the
  angle at a larger size, and a last position fix at full size. Candidates
  are scored by how well the fine detail agrees where the two overlap; a
  score under `MIN_SCORE` is refused, so scans that do not overlap give an
  error instead of a wrong picture. Pixels are blended by their distance
  from their own scan's edge. Parts must have the same dpi. Tested on real
  300 dpi scans cut into two and four overlapping parts that were turned by
  up to 2.3 degrees, upside down and a quarter turn: the angles came back
  exact and the joins are not visible. Not tested with a real original
  moved by hand between scans.
- **Repairs** (`repair.py`, the Repair tab):
  - *Fix faded or red-tinted colours*, Warmth and Tint are per-page
    adjustments (`adj["restore"]`, `"warmth"`, `"tint"`) applied in
    `apply_adjust` right after Negative, so Reset undoes them and the scan
    is kept. The fix gives each channel its own black and white point and
    bends the midtones until near-gray areas are gray. It also brightens a
    good scan a little; it is a checkbox, not a default.
  - *Remove dust and scratches* changes the page itself. It takes what is
    small (up to about 0.6 mm), stands out from its surroundings and lies
    alone. Crowds of specks (print screen dots, grain) and long thin dark
    lines (outlines, letters) are left alone; "Also dark lines" takes a hair.
    A full stop looks like a speck, so it suits photos, not text. The crowd
    and line checks need OpenCV; without it more of the picture is touched.
  - *Paint over what to remove* rebuilds the painted area when the mouse
    button is let go (`remove_object` -> `_patch_fill`): a content-aware
    fill in the PatchMatch / Wexler manner. Every patch that touches the
    gap looks for the most similar patch in the picture around it, the gap
    is rebuilt from those matches, and this is repeated from a small copy
    of the picture up to full size, so edges and texture carry on through
    the gap. The final pixels are copied from the picture itself (real
    grain), and `_tone_shift` evens out a remaining step in brightness.
    It takes 2 to 8 s and runs in the background. It can only reuse what
    is elsewhere in the picture: it will not invent a face or a hand.
    `simple=True` is the old smooth fill (`_smooth_fill`), also the
    fallback when there is too little picture around. Needs OpenCV;
    without it the brush shows a message and does nothing.
  - *Fill the gap with AI* (a checkbox under the brush; `remove_object(
    ..., ai=True)`) first asks the LaMa inpainting model what belongs in
    the gap. The model is OpenCV's own export (`opencv/inpainting_lama` on
    huggingface.co, Apache licence, 88 MB), run by OpenCV's `dnn` module
    on the CPU, so nothing else is installed and no scan leaves the PC.
    The first tick offers to download it (`download_model`: resumes, and
    checks the SHA-256) into `models/`. The model sees a square of 512 x
    512 pixels (`_ai_guess`: the gap plus about as much again around it,
    shrunk to fit). Up to 1.3 times enlargement (`AI_SHARP`) its answer is
    used as it is. Beyond that the answer is too soft, so it becomes the
    `guide` of the content-aware fill: `_patch_level` then looks for
    pieces of the picture that resemble the AI's answer instead of its own
    guess, and the gap gets the AI's shapes with the scan's sharpness.
    OpenCV needs about 30 s to read the model, once per run, and then 3 to
    8 s per stroke. `warm_up()` starts reading it in the background when
    the brush is switched on with the AI box ticked; a stroke that comes
    sooner waits and says so. Tried on one scan (a printed box): it
    carries a straight edge through the gap where the plain fill leaves a
    step, and it turns half-covered lettering into letter-like blobs.
  - *Click something white or gray* (`white_point`, `adj["balance"]`) is
    the fourth colour adjustment: three gains that make the clicked spot
    neutral. Reset clears it.
  - *Fix red eyes* (`red_eye`): each click looks, within the brush size,
    for strongly red pixels and makes them dark and gray. Nothing red
    there: a message, nothing changes.
  - The mouse tools share one variable, `tool_v` ("" / "brush" / "redeye" /
    "picker"); `_click_tool` handles the two that work by clicking.
  - *Undo last repair* (also Ctrl+Z) takes back every change to the page
    itself: dust removal, brush strokes, red eyes, the Clean tab, and
    crop / rotate / flip, per page (`Page.undo`, up to 40 steps or 600 MB).
- **Clean tab** (`repair.py`; each button changes the page, Undo takes it
  back; all go through `_repair_job`):
  - *Remove print dots* (`screen_period`, `descreen`): a printed picture
    is made of a regular dot screen, which shows as sharp spikes in the
    Fourier transform. The strongest spike gives the dot spacing, and the
    page is blurred by just that much and sharpened again. No spike: a
    message and no change. Dense small text can also set it off, so it
    is a button, never automatic.
  - *Reduce noise* (`denoise`): OpenCV's non-local means, in bands;
    without OpenCV a weaker median blend.
  - *Whiten paper, remove show-through* (`clean_document`): estimates the
    paper's brightness everywhere (`_paper`) and stretches it to white, so
    gray paper, shadows at a book's fold and faint print showing through
    from the back go, and the ink stays.
  - *Remove punch holes* (`remove_punch_holes`): round dark spots of 4 to
    8 mm within 25 mm of an edge are filled with paper colour. Only on
    light pages (a photo is left alone). Needs OpenCV.
  - `is_blank` is behind **One click > Skip blank pages**: a page with
    almost no ink (faint show-through does not count) is not added.
  All of these were tried on made-up pages and on one scan of a printed
  box, not yet on a pile of real documents and old photos.
- **Page view: zoom and compare.** Mouse wheel zooms at the pointer (up to
  8 screen pixels per page pixel), dragging moves the picture (left button
  when no tool is on, middle or right button always), and the top bar has
  − / Fit / 1:1 / +; keys +, −, 0 and 1 do the same. `zoom` 1 means
  "fits", `pan` is the centre as fractions, and `_page_geo` (canvas
  position of page pixel (0, 0), screen pixels per page pixel) is what
  every mouse tool uses to find its place on the page. Only the visible
  part is rendered (`Page.view`). Holding **Compare** (or the C key) shows
  `Page.original`, the scan before any repair or adjustment.
- **Searchable PDFs** (`scan_extras.save_searchable_pdf`, on by default:
  File > Make PDFs searchable). Windows' OCR gives every word with its
  rectangle (`ocr_words`); the PDF is written by hand: each page is the
  scan as a JPEG (black & white pages as 1-bit, exact) with the words
  drawn on top in invisible text (render mode 3) in Helvetica, stretched
  to each word's width. So a viewer can search, select and copy, and the
  page looks exactly like the scan. Text is stored in Western (cp1252)
  letters; anything else becomes "?". If Windows has no OCR language the
  PDF is saved the old way and the status line says so. Checked: the file
  opens and renders in Windows' own PDF engine and the text layer is in
  the page; not yet tried in Acrobat or a browser by a person.
- **One click tab and menu** (profiles). `_fill_oneclick()` fills both from
  the same list; on the tab each profile is a button with a note under it
  (`note` in the built-in ones, `_profile_note()` words it for your own),
  and the list scrolls once it is longer than the tab. Five tabs only fit
  across the side panel with the tab padding at 4 px: a longer tab name or
  a sixth tab needs a wider panel. A profile is a dict: scan settings
  (`mode`, `dpi`, `area`: "full" / "a4" / "selection" / four numbers),
  `split`, `straighten`, `clean` (whiten paper), `restore` (colour fix)
  and what happens `then`: "save" (into `folder` or the quick-save folder,
  as `format`, named `Scan_<date>_<number>`), "print" (a photocopy:
  Windows' print dialog), "clipboard" or "pages". Four are built in
  (`BUILTIN_PROFILES`); "Save the current settings as a profile..." adds
  your own to `settings.json`. All scanning, button or profile, goes
  through `ScannerApp._scan`. **Quick save** (Ctrl+Shift+S) saves all
  pages under the next free automatic name without asking; the folder is
  `Documents\Scans` unless File > Quick-save folder... says otherwise.
- **Copy** (Ctrl+C, `scan_extras.copy_image`) puts the page on the
  clipboard as a picture (CF_DIB). Its picture format is checked; the
  actual hand-over to Windows could not be tried from the test session
  (Windows refused clipboard access there), so it has only been seen
  working through a stand-in.
- **The packaged app** (`build_exe.bat` -> `dist\CanoScan.exe`, about
  90 MB, one file, no Python needed on the PC). PyInstaller packs
  `CanoScan.pyw`, the Python packages, `sane\bin`, `sane\etc` and the
  icon. At each start the file unpacks itself to a temporary folder
  (`sys._MEIPASS`), which is thrown away afterwards, so `app_paths.py`
  sends everything that must last to `%LOCALAPPDATA%\CanoScan`: `home\`
  (settings, timings, plustek's calibration), `Log\` and `models\`. Run
  from source nothing moves: those stay in the project folder. The .exe
  has no console, so it is also its own driver installer (**Install
  driver** starts `CanoScan.exe --winusb --install` as administrator) and
  takes the command-line options of `canoscan.py` (output only shows when
  redirected to a file). It is not signed: Windows SmartScreen may ask
  before the first start on another PC. The AI model is not inside; the
  app downloads it when the AI fill is first ticked, or takes it from a
  `models` folder beside the .exe or one folder up (so `dist\CanoScan.exe`
  here uses the project's `models\`). `CanoScan.exe --about > about.txt`
  checks every part of a packaged copy.
- **Negative** is a per-page adjustment (`adj["invert"]`), applied first in
  `apply_adjust()`, so it is undone by Reset like the others. It inverts
  the colours; it does not remove the orange mask of colour film negatives
  (these scanners cannot scan film anyway).
- **`scan()` returns before the scan bar is home.** As soon as the last
  line of the picture is in `scanimage`'s output file, `scan()` loads it and
  returns; `scanimage` goes on driving the bar home (up to 17 s on the
  LiDE 20) under its reader thread, which then deletes the temp file and
  logs "scan bar home Ns after the picture". `parking()` is true meanwhile.
  The next `scan()`, `read_caps()` or `list_devices()` waits for it
  (`_wait_home`), and that thread is not a daemon, so Python does not exit
  (and `scanimage` is not cut off) before the bar is home. The window is
  usable during the return; a scan started then shows "Waiting for the scan
  bar to get back home...". `wait_home=True` gives the old behaviour
  (`tests/scan_all_dpi.py` uses it, so its times are whole cycles). A driver
  error seen before the picture is complete still fails the scan; one that
  comes during the return is only logged. Spooling drivers (LiDE 70) are not
  affected: their `scanimage` exits right after the picture.
- **The orange line on the glass after a scan** is the returning scan bar.
  The scanner does not report where the bar is: `parking_bar()` works it
  out from where the scan ended and how long the way home took after
  earlier scans (`"<model>|home"` in `timings.json`, 18 mm/s to start with).
- **The icon** is set in `ScannerApp.__init__` (`iconbitmap`); `run()` also
  gives the process its own AppUserModelID, otherwise the taskbar shows
  Python's icon and groups the window with other Python programs.
- **Windows timers are coarse.** A `usleep(1 ms)` in driver code sleeps about
  15.6 ms on Windows. That broke the LiDE 70 at 1200 dpi (see
  `_build/patches/`). Suspect it whenever a driver is slower here than on
  Linux.
- The compiled SANE code is GPL-2.0-or-later. Keep that in mind if the
  `sane/` folder is ever redistributed.

## Rebuilding the driver

The build lives in `_build/` and never touches the rest of the system (Cygwin
is installed with `--no-admin` and `--no-write-registry`).

- `_build/` is not in the git repository (it is about 1 GB). To rebuild from
  a fresh clone: install Cygwin into `_build/cygwin` with the packages
  below, put the two source archives into `_build/dl/`, and correct the
  project path at the top of `build.sh` and in the command below if the
  project is not in `D:\Projects\CanoScan LiDE 20`.
- `_build/dl/` holds the Cygwin installer, `sane-backends-1.4.0.tar.gz` and
  `libusb-1.0.27.tar.bz2`. libusb is built unmodified. SANE gets two small
  fixes to its LiDE 70 driver, applied by `_build/patches/apply.sh`:
  accurate 1 ms waits (without them a full-width 1200 dpi scan overflows the
  scanner's buffer and stops after about 15 seconds) and a working cancel
  (upstream's `sane_cancel()` does nothing, so Stop could not work). SANE
  1.4.0 is still the latest release (checked December 2026).
- `_build/cygwin/` is the private Cygwin root. Packages: `gcc-core`,
  `gcc-g++` (SANE's configure insists on a C++ compiler), `make`,
  `pkg-config`, `libusb1.0-devel`.
- `_build/cygwin/home/build/build.sh` builds libusb as a static library,
  configures SANE with the backends in its `BACKENDS` line, static,
  preloaded, builds, and
  copies `scanimage.exe` plus `cygwin1.dll` into `sane/bin`. Add `clean` to
  rebuild from scratch. Close the app first: a running scan keeps
  `scanimage.exe` locked.

```powershell
& "_build\cygwin\bin\bash.exe" --login -c "/bin/bash /home/build/build.sh clean"
```

Six things in that script matter and should not be dropped:

- **Cleaning `backend/` when the backend list changes:** the list of
  built-in drivers (`backend/dll-preload.h`) is generated once and `make`
  does not refresh it, so a new backend would compile but not be linked in.

- **Building libusb 1.0.27 ourselves:** Cygwin only packages libusb 1.0.21
  (2016). With it, scans stalled for about a second and then failed with
  pipe errors, and a failed scan hung for another 70 seconds.
- **Forcing `USE_PTHREAD` in `include/sane/config.h`:** by default SANE on
  Cygwin reads scan data in a `fork()`ed child, and a child process does not
  inherit libusb's WinUSB handle, so the reader has to be a thread. SANE's
  configure refuses thread mode on Cygwin even with `--enable-pthread`
  (because `pthread_t` is a pointer there), so the script patches the define
  in after configure.
- **`-D_GNU_SOURCE` in `CXXFLAGS` and the extra DLLs:** `genesys` is C++11.
  Without the define it does not compile on Cygwin (`usleep` undeclared), and
  `scanimage.exe` then needs `cygstdc++-6.dll`, `cyggcc_s-seh-1.dll`,
  `cygiconv-2.dll` and `cygintl-8.dll` beside it or it exits at once with
  0xC0000135 and no message.
- **`-Wno-error=int-conversion` and friends in `CFLAGS`:** `sanei_scsi.c`
  (unused here, but always compiled) fails on current GCC without them.
- **Building only `include lib sanei backend frontend`:** a plain top-level
  `make` also enters `tools/`, which fails on Cygwin.

Routes that were ruled out on this machine:

- **WSL2 + usbipd:** virtualization is disabled in the BIOS, so WSL2 cannot
  start.
- **MSYS2's prebuilt `mingw-w64-sane` package:** it is built without the
  `plustek` backend.

## USB reliability: the port matters

On the first USB port tried, **colour** scans kept knocking the scanner off
USB: reads failed (Windows error 31), Windows re-enumerated the device, and
once it came back as "Unknown USB Device (Device Descriptor Request Failed)"
and had to be replugged. Moving the cable to a different port fixed it.

- **Bad port:** a root port of the *AMD USB 3.10 eXtensible Host Controller*
  (chipset, `VEN_1022&DEV_43B9`). Gray scans always worked there; colour
  scans failed where the original was very dark, in the same place on
  repeated scans.
- **Good port:** a root port of the *ASMedia USB 3.1 eXtensible Host
  Controller* (`VEN_1B21&DEV_1343`). The colour scans that had failed passed
  4 of 4, and `tests/scan_all_dpi.py` completed 14 of 14 whole-glass colour
  scans (75 to 1200 dpi, two passes each) with the scanner staying on the
  same device number throughout.
- Whether the cause is that controller with full-speed (USB 1.1) devices or
  that one socket's power or wiring is not known. If dropouts come back, try
  another port first, then another cable or a powered USB 2.0 hub.
- It was not the read strategy. A patch that read only what the scanner's
  buffer-fill register (0x01) reported made colour scans fail more often on
  the bad port and was removed (kept in `_build/attic/` for reference).
- Whole-glass colour scan times on the good port: 75 dpi 49 s, 150 dpi 62 s,
  300 dpi 103 s, 600 dpi 158 s, 1200 dpi 287 s.
- For a trace, run with `--debug`, or run `scanimage` by hand with
  `SANE_DEBUG_PLUSTEK=30`, `SANE_DEBUG_SANEI_USB=4` and `LIBUSB_DEBUG=4`.
  Traces from the bad port are in `Log/usb-investigation/`.

## Installing the WinUSB driver

This is needed once per USB port. It needs an administrator account. Nothing
is downloaded: WinUSB ships with Windows.

Use a USB port on the motherboard (the sockets on the back of the PC), not a
hub or a front-panel socket: the scanner is powered through the cable. The
window says so under its title.

### The quick way: the Install driver button

Press **Install driver** in the window (top left, under the USB note), or run
`python winusb_setup.py --install`. It checks what the scanner uses now, asks
before changing anything, and Windows then shows its administrator prompt.

`winusb_setup.py` does the same thing as the manual steps below through
Windows' SetupAPI: it picks the "WinUsb Device" entry of Windows' own
`C:\Windows\INF\winusb.inf` for the scanner and installs it with
`DiInstallDevice`. No INF of ours, no certificate and no download are
involved. The elevated copy writes its result to `Log/winusb-install.json`.

Tested on this PC, both in about 5 seconds and with no restart:

- A first install on a scanner with no driver: the LiDE 70, freshly plugged
  into the port the LiDE 20 had used (Windows showed it with a failed-install
  error). SANE found it straight after.
- A forced reinstall (`--install --force`) on the LiDE 20, which already had
  the driver. Windows re-attached the scanner (libusb device number went from
  002:002 to 002:003) and a colour scan worked straight after.

If the button fails, use the manual steps.

### By hand, in Device Manager

> **Moving the cable means doing this again.** The scanner has no serial
> number, so Windows treats it as a new device on every port it has not seen
> it on. After plugging it into a different port it shows up under **Other
> devices** again and the app reports "The scanner was not found" until the
> driver is installed for that port (button or steps below). (Confirmed on this PC when the
> scanner was moved from the AMD chipset controller to an ASMedia port.)
> Going back to a port that was already set up needs nothing.

**1. Open Device Manager and find the scanner.** With no driver it appears
under **Other devices** as **CanoScan** with a warning icon.

![CanoScan listed under Other devices with a warning icon](docs/images/winusb-1-no-driver.png)

**2. Start the driver wizard.** Right-click **CanoScan** and choose
**Update driver**, then:

- **Browse my computer for drivers**
- **Let me pick from a list of available drivers on my computer**
- pick **Universal Serial Bus devices** and click **Next**

**3. Pick WinUsb Device.** Select **WinUsb Device** in the Manufacturer list
and **WinUsb Device** in the Model list, then click **Next**. Accept the
"Update Driver Warning" that says Windows cannot verify compatibility.

![Driver picker with WinUsb Device selected as manufacturer and model](docs/images/winusb-2-pick-winusb-device.png)

**4. Check the result.** The scanner now sits under **Universal Serial Bus
devices** as **CanoScan**, with no warning icon.

![CanoScan listed under Universal Serial Bus devices](docs/images/winusb-3-installed.png)

To confirm from PowerShell (expect `Status: OK` and `Service: WINUSB`):

```powershell
Get-PnpDevice -PresentOnly | Where-Object InstanceId -match 'VID_04A9&PID_220D' | Format-List FriendlyName, Status, Service
```

To undo it, right-click **CanoScan** in Device Manager, choose **Uninstall
device**, and tick the option to remove the driver.
