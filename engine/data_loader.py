from collections import defaultdict
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# Define project root relative to this file and target paths safely
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config" / "haikyuu_config.json"
DATA_DIR = PROJECT_ROOT / "data"

# Ensure required subdirectories exist
(DATA_DIR / "cards").mkdir(parents=True, exist_ok=True)
(DATA_DIR / "mechanics").mkdir(parents=True, exist_ok=True)
(DATA_DIR / "mechanics" / "bonds").mkdir(parents=True, exist_ok=True)
(DATA_DIR / "story").mkdir(parents=True, exist_ok=True)

# Check for required files
if not CONFIG_PATH.exists():
    logger.critical(f"Missing config file at: {CONFIG_PATH}")
    raise SystemExit(1)

# Load game config once into memory on startup
with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    CONFIG = json.load(f)

# 1. Load Cards
CARDS_BY_ID = {}
CARDS_BY_RARITY = {"R": [], "SR": [], "SSR": []}
BIRTHDAYS_BY_DATE = defaultdict(list)

for json_file in (DATA_DIR / "cards").glob("*.json"):
    with open(json_file, "r", encoding="utf-8") as f:
        for card in json.load(f):
            CARDS_BY_ID[card["id"]] = card
            CARDS_BY_RARITY[card["rarity"]].append(card["id"])
            BIRTHDAYS_BY_DATE[card["birthday"]].append(card)

def _load_json_items(file_path: Path, target_dict: dict, item_name: str):
    """Helper to safely load list-based JSON config files into a dictionary by 'id'."""
    if file_path.exists():
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                for item in json.load(f):
                    target_dict[item["id"]] = item
        except Exception as e:
            logger.error(f"Failed to parse {item_name} file {file_path.name}: {e}")
    else:
        logger.warning(f"Missing {item_name} file at: {file_path}")

# 2. Load Mechanics (Specialties)
SPECIALTIES_BY_ID = {}
_load_json_items(DATA_DIR / "mechanics" / "specialties.json", SPECIALTIES_BY_ID, "specialties")

# 3. Load Mechanics (Synergies)
SYNERGIES_BY_ID = {}
_load_json_items(DATA_DIR / "mechanics" / "synergies.json", SYNERGIES_BY_ID, "synergies")

# 4. Load Mechanics (Bonds - Directory-based)
BONDS_BY_ID = {}
bonds_dir = DATA_DIR / "mechanics" / "bonds"

if bonds_dir.exists():
    for json_file in bonds_dir.glob("**/*.json"):
        _load_json_items(json_file, BONDS_BY_ID, "bond")
else:
    logger.warning(f"Missing bonds directory at: {bonds_dir}")

# 5. Load Top of the Court Weekly Opponents
TOTC_OPPONENTS_BY_ID = {}
_load_json_items(DATA_DIR / "totc.json", TOTC_OPPONENTS_BY_ID, "totc")
TOTC_OPPONENTS = sorted(TOTC_OPPONENTS_BY_ID.values(), key=lambda opp: opp["week_index"])

# 6. Load Story Mode Arcs & Stages
STORY_STAGE_COLUMNS: dict[str, str] = {
    "summer_interhigh": "story_summer_interhigh_stage",
    "tokyo_expedition": "story_tokyo_expedition_stage",
    "spring_tournament": "story_spring_tournament_stage",
    "miyagi_training_camp": "story_miyagi_training_camp_stage",
    "tokyo_nationals": "story_tokyo_nationals_stage",
}
STORY_ARC_ORDER = list(STORY_STAGE_COLUMNS.keys())

STORY_ARCS_BY_KEY: dict[str, list[dict]] = {}

for arc_key in STORY_ARC_ORDER:
    arc_file = DATA_DIR / "story" / f"{arc_key}.json"
    if not arc_file.exists():
        logger.critical(f"Missing story arc file at: {arc_file}")
        raise SystemExit(1)

    with open(arc_file, "r", encoding="utf-8") as f:
        stages = json.load(f)

    stages_sorted = sorted(stages, key=lambda stage: stage["stage"])
    STORY_ARCS_BY_KEY[arc_key] = stages_sorted

STARTER_PACK = CONFIG["STARTER_PACK"]
DAILY_REWARD = CONFIG["DAILY_REWARD"]
BIRTHDAY_REWARD = CONFIG["BIRTHDAY_REWARD"]
SCOUT_CONFIG = CONFIG["SCOUT"]
TRAINING_CONFIG = CONFIG["TRAINING"]
TEAM_CONFIG = CONFIG["TEAM"]
STORY_CONFIG = CONFIG["STORY"]
MATCH_CONFIG = CONFIG["MATCH"]
TOTC_CONFIG = CONFIG["TOTC"]
TOKYO_TRIP_CONFIG = CONFIG["TOKYO_TRIP"]
COLLECTION_CONFIG = CONFIG["COLLECTION"]
ADMIN_PACK = CONFIG["ADMIN_PACK"]

ITEM_METADATA = {
    "pass": {"singular": "Match Pass", "plural": "Match Passes", "emoji": "🪪"},
    "coin": {"singular": "Scout Coin", "plural": "Scout Coins", "emoji": "🪙"},
    "ball": {"singular": "Practice Ball", "plural": "Practice Balls", "emoji": "🏐"},
    "drink": {"singular": "Sports Drink", "plural": "Sports Drinks", "emoji": "🥤"},
    "voucher": {"singular": "Drink Voucher", "plural": "Drink Vouchers", "emoji": "🎟️"},
    "scrap": {"singular": "Voucher Scrap", "plural": "Voucher Scraps", "emoji": "🧾"},
}

STARTING_SLOTS = [
    "setter", "opposite", "wing_spiker_1", "wing_spiker_2",
    "middle_blocker_1", "middle_blocker_2", "libero"
]

ALL_SLOTS = STARTING_SLOTS + ["pinch_server"]

POSITION_MAPPING = {
    "setter": "S",
    "opposite": "OP",
    "wing_spiker_1": "WS",
    "wing_spiker_2": "WS",
    "middle_blocker_1": "MB",
    "middle_blocker_2": "MB",
    "libero": "L",
    "pinch_server": "PS"
}