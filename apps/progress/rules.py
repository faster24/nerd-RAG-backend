"""Game rules for "Path of the Scholar". Keep in sync with docs/gamification-design.html (section 5)."""

REALMS = [
    ("body_tempering", "Body Tempering", 0),
    ("qi_condensation", "Qi Condensation", 300),
    ("foundation", "Foundation Establishment", 900),
    ("core_formation", "Core Formation", 2000),
    ("nascent_soul", "Nascent Soul", 4000),
]
REALM_CAP = 6000  # Top of Nascent Soul's band; Late stage stays full beyond it
STAGES = ["Early", "Middle", "Late"]

XP_PER_CORRECT = 10
VICTORY_PERCENT = 70
VICTORY_XP = 50
REVIEW_XP = 2
REVIEW_DAILY_CAP = 60

# key: (title, goal, xp). Three are drawn per user per local day.
MISSIONS = {
    "win_duel": ("Win 1 duel", 1, 50),
    "meditate_10": ("Meditate on 10 cards", 10, 40),
    "two_topics": ("Study 2 different topics", 2, 50),
    "perfect_duel": ("Score 100% in a duel", 1, 80),
    "new_manual": ("Write a new manual (generate a quiz or flashcards)", 1, 30),
    "keep_streak": ("Keep meditation unbroken (earn Qi today)", 1, 30),
}
MISSIONS_PER_DAY = 3

BADGES = {
    "first_blood": "First Blood",
    "flawless_victory": "Flawless Victory",
    "unbroken_meditation": "Unbroken Meditation",
    "wanderer": "Wanderer of Three Realms",
    "library_keeper": "Library Keeper",
    "elder_slayer": "Elder Slayer",
    "diligent_disciple": "Diligent Disciple",
    "breakthrough": "Breakthrough",
}

# Stage index (0 = Body Tempering Early ... 14 = Nascent Soul Late) -> cosmetics unlocked there.
# Ids match the files in src/assets/mascot/<slot>/<id>.svg (auras are realm colours on aura.svg).
UNLOCKS = {
    0: [("robe", "grey"), ("weapon", "wooden-sword")],
    1: [("head", "headband")],
    2: [("frame", "bamboo")],
    3: [("aura", "jade")],
    4: [("robe", "jade")],
    5: [("weapon", "steel-sword")],
    6: [("aura", "azure")],
    7: [("head", "scholar-hat")],
    8: [("frame", "cloud")],
    9: [("aura", "gold")],
    10: [("robe", "crimson")],
    11: [("weapon", "feather-fan")],
    12: [("aura", "violet")],
    13: [("frame", "dragon")],
    14: [("aura", "white-gold")],
}
SLOTS = ("robe", "weapon", "head", "frame", "aura")
DEFAULT_EQUIPPED = {"robe": "grey", "weapon": "wooden-sword", "head": None, "frame": None, "aura": None}
