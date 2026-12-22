# What is in this folder

The scanner driver the app runs: SANE's `scanimage` built for Windows with
Cygwin, plus the files it needs. Nothing here is installed into Windows.

| File | What it is | Version | Licence | Source |
| --- | --- | --- | --- | --- |
| `bin/scanimage.exe` | SANE front end with the `plustek`, `canon_lide70` and `genesys` drivers built in | sane-backends 1.4.0, with the two small changes in `_build/patches/` | GPL 2 or later (drivers: with the SANE exception) | https://gitlab.com/sane-project/backends |
| (inside `scanimage.exe`) | libusb, linked in | 1.0.27, unchanged | LGPL 2.1 or later | https://github.com/libusb/libusb |
| `bin/cygwin1.dll`, `bin/kill.exe` | Cygwin runtime and its `kill` | cygwin 3.6.12-1 | LGPL 3 or later / GPL 3 or later | https://cygwin.com |
| `bin/cyggcc_s-seh-1.dll`, `bin/cygstdc++-6.dll` | GCC runtime libraries | 14.4.0-1 | GPL 3 or later with the GCC runtime library exception | https://gcc.gnu.org |
| `bin/cygiconv-2.dll` | libiconv | 1.19-2 | LGPL 2.1 or later | https://www.gnu.org/software/libiconv/ |
| `bin/cygintl-8.dll` | gettext runtime (libintl) | 0.26-2 | LGPL 2.1 or later | https://www.gnu.org/software/gettext/ |
| `etc/sane.d/*.conf` | SANE's driver settings, as shipped | sane-backends 1.4.0 | as SANE | |

The Cygwin files are unchanged copies from the Cygwin packages named above;
their sources are on any Cygwin mirror. `scanimage.exe` is rebuilt from
source by `_build/cygwin/home/build/build.sh`, which applies
`_build/patches/apply.sh`. See "Rebuilding the driver" in `CLAUDE.md`.
