"""The scanners this app knows about.

Taken from the supported-device lists of SANE 1.4.0 (doc/descriptions/*.desc
in the source under _build/): every Canon LiDE model, and the N-series models
that share a driver with one. All are Canon USB devices (vendor id 04A9).
The LiDE 300 and 400 are left out: their SANE driver (pixma) is not in our
scanimage build, and Canon still ships Windows drivers for them.

Only the models marked TESTED have been scanned with on this setup. The others
use the same code path with the driver SANE lists for them, but nobody has
tried them here.
"""

VENDOR = "04A9"

# (key, USB product id, name, SANE backend, also sold as)
SCANNERS = [
    ("lide20",   "220D", "CanoScan LiDE 20",           "plustek",      "N670U, N676U"),
    ("lide25",   "2220", "CanoScan LiDE 25",           "plustek",      ""),
    ("lide30",   "220E", "CanoScan LiDE 30",           "plustek",      "N1240U"),
    ("lide50",   "2213", "CanoScan LiDE 35 / 40 / 50", "genesys",      ""),
    ("lide60",   "221C", "CanoScan LiDE 60",           "genesys",      ""),
    ("lide70",   "2225", "CanoScan LiDE 70",           "canon_lide70", ""),
    ("lide80",   "2214", "CanoScan LiDE 80",           "genesys",      ""),
    ("lide90",   "1900", "CanoScan LiDE 90",           "genesys",      ""),
    ("lide100",  "1904", "CanoScan LiDE 100",          "genesys",      ""),
    ("lide110",  "1909", "CanoScan LiDE 110",          "genesys",      ""),
    ("lide120",  "190E", "CanoScan LiDE 120",          "genesys",      ""),
    ("lide200",  "1905", "CanoScan LiDE 200",          "genesys",      ""),
    ("lide210",  "190A", "CanoScan LiDE 210",          "genesys",      ""),
    ("lide220",  "190F", "CanoScan LiDE 220",          "genesys",      ""),
    ("lide600",  "2224", "CanoScan LiDE 600 / 600F",   "canon_lide70", ""),
    ("lide700f", "1907", "CanoScan LiDE 700F",         "genesys",      ""),
    ("n650u",    "2206", "CanoScan N650U / N656U",     "plustek",      ""),
    ("n1220u",   "2207", "CanoScan N1220U",            "plustek",      ""),
]

# A scanner that is not on this PC's USB at all: one shared in the network by
# AirSane (or any other eSCL / "AirScan" scanner). It needs no driver here and
# comes first in the window's list. (key, name, what canoscan.py drives it with)
NETWORK = ("airsane", "Network scanner (AirSane)", "escl")

TESTED = ("airsane", "lide20", "lide70")


def hwid(product_id):
    """Windows hardware id of a Canon USB device, e.g. USB\\VID_04A9&PID_220D."""
    return f"USB\\VID_{VENDOR}&PID_{product_id.upper()}"
