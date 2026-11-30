"""Default reference speeds by ICAO type designator.

Approximate published figures meant as a starting point. Every pilot should set
the slider to their own AFM/POH Vref for their usual landing weight.
weights: (light_lb, heavy_lb) paired with vref (light_kias, heavy_kias).
"""

TYPES = {
    "SF50": {"vref": (76, 89), "weights": (4500, 6000), "default": 81, "desc": "Cirrus SF50 Vision Jet",
             "drag_tip": "With no speed brakes, use early gear extension as the drag device when ATC keeps you fast"},
    "SR22": {"vref": (74, 82), "default": 78, "desc": "Cirrus SR22"},
    "SR22T": {"vref": (74, 82), "default": 78, "desc": "Cirrus SR22T"},
    "S22T": {"vref": (74, 82), "default": 78},
    "SR20": {"vref": (70, 78), "default": 75, "desc": "Cirrus SR20"},
    "PC12": {"vref": (78, 95), "default": 85, "desc": "Pilatus PC-12"},
    "TBM": {"vref": (78, 90), "default": 85, "desc": "Daher TBM 700 to 960"},
    "C172": {"vref": (58, 66), "default": 62},
    "C182": {"vref": (60, 70), "default": 65},
    "P28A": {"vref": (60, 68), "default": 64},
    "BE36": {"vref": (70, 80), "default": 75},
    "TBM9": {"vref": (78, 90), "default": 85},
    "TBM8": {"vref": (78, 90), "default": 85},
    "TBM7": {"vref": (78, 90), "default": 85},
    "EA50": {"vref": (80, 95), "default": 88},
    "C510": {"vref": (85, 100), "default": 92},
    "C525": {"vref": (95, 110), "default": 102},
    "C25A": {"vref": (95, 112), "default": 105},
    "C25B": {"vref": (95, 115), "default": 108},
    "BE20": {"vref": (95, 110), "default": 102},
    "PC24": {"vref": (90, 110), "default": 100},
}

GENERIC = {"vref": (55, 140), "default": 80}

# The site's types (SML-7) and how to find them in the FAA registry: (manufacturer
# prefix, model regex) over ACFTREF.txt. The FAA lists every TBM 700/850/9xx as
# "TBM 700"; the manufacturer test keeps Grumman's TBM-3 Avenger out.
SCORED = {
    "SF50": [("CIRRUS", r"SF50")],
    "SR20": [("CIRRUS", r"SR20")],
    "SR22": [("CIRRUS", r"SR22")],
    "SR22T": [("CIRRUS", r"SR22T")],
    "PC12": [("PILATUS", r"PC-?12(/.*)?")],
    "TBM": [("SOCATA", r"TBM[- ]?700.*"), ("EADS SOCATA", r"TBM[- ]?700.*"),
            ("COMPAGNIE DAHER", r"TBM[- ]?700.*"), ("DAHER", r"TBM[- ]?700.*")],
}


def types_arg(value):
    """'SR20,SR22 , pc12' -> ['SR20', 'SR22', 'PC12']."""
    return [t.strip().upper() for t in (value or "").split(",") if t.strip()]


def info(type_code):
    d = dict(TYPES.get((type_code or "").upper(), GENERIC))
    d["known"] = (type_code or "").upper() in TYPES
    return d
