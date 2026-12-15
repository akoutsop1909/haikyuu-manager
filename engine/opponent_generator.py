import random
from engine.data_loader import CARDS_BY_RARITY, CARDS_BY_ID, BONDS_BY_ID, SYNERGIES_BY_ID, TEAM_CONFIG, MATCH_CONFIG, \
    STARTING_SLOTS, POSITION_MAPPING
from engine.game_logic import calculate_card_stats

# Module-level constants
DIFFICULTY_SETTINGS = MATCH_CONFIG["difficulties"]
MIN_SYNERGY_COUNT = TEAM_CONFIG["min_synergy_players"]


def unpack_opponent_team(opponent_data: dict) -> tuple[dict, list[dict], dict]:
    """Unpacks an opponent dictionary into (lineup, cards_list, slot_to_id_mapping)."""
    lineup = opponent_data.get("lineup", {})
    cards_list = opponent_data.get("cards_list", [])
    slot_to_id = {slot: p_data["id"] for slot, p_data in lineup.items() if "id" in p_data}
    return lineup, cards_list, slot_to_id


def _build_opponent_card_info(card: dict, level: int, resonance: int) -> dict:
    scaled_stats = calculate_card_stats(card["base_stats"], level, card["rarity"], resonance)

    card_info = {
        "id": card["id"],
        "name": card["name"],
        "school": card["school"],
        "position": card["position"],
        "rarity": card["rarity"],
        "level": level,
        "resonance": resonance,
        "scaled_stats": scaled_stats,
    }

    if card["position"] == "S":
        card_info["specialty_id"] = card["specialty_id"]

    return card_info


def build_preset_team(preset_data: dict) -> dict:
    """Builds an opponent-compatible dict {'lineup': ..., 'cards_list': ...} from a preset team config."""
    raw_lineup = preset_data["lineup"]
    preset_lineup = {}
    preset_cards_list = []

    for slot, slot_cfg in raw_lineup.items():
        card = CARDS_BY_ID[slot_cfg["card_id"]]
        card_info = _build_opponent_card_info(card, level=slot_cfg["level"], resonance=slot_cfg["resonance"])
        preset_lineup[slot] = card_info
        preset_cards_list.append(card_info)

    return {
        "lineup": preset_lineup,
        "cards_list": preset_cards_list,
    }


def generate_opponent_team(difficulty: str) -> dict:
    config = DIFFICULTY_SETTINGS[difficulty]

    allowed_rarities = config["rarities"]
    min_lvl, max_lvl = config["level_range"]
    min_res, max_res = config["resonance_range"]
    force_synergy = config["force_school_synergy"]
    target_bonds = config["target_bonds_count"]
    allowed_bond_sizes = config["allowed_bond_sizes"]
    mandatory_synergy_size = config.get("mandatory_synergy_bond_size")
    has_pinch_server = config["has_pinch_server"]

    # 1. Determine Synergy School safely based on allowed rarities
    selected_school = None
    if force_synergy:
        all_schools = [data["school"] for data in SYNERGIES_BY_ID.values()]
        selected_school = random.choice(all_schools)

    # 2. Select valid bond companion pairs
    forced_card_ids = set()
    if target_bonds > 0:
        synergy_bonds = []
        other_bonds = []

        for bond in BONDS_BY_ID.values():
            req_ids = bond["required_players"]

            if all(cid in CARDS_BY_ID and CARDS_BY_ID[cid]["rarity"] in allowed_rarities for cid in req_ids):
                if len(req_ids) not in allowed_bond_sizes:
                    continue

                if selected_school:
                    if all(CARDS_BY_ID[cid]["school"] == selected_school for cid in req_ids):
                        synergy_bonds.append(req_ids)
                    else:
                        other_bonds.append(req_ids)
                else:
                    synergy_bonds.append(req_ids)

        chosen_bonds = []
        remaining_slots = target_bonds

        # 1. Prioritize mandatory synergy bond size dynamically if configured
        if mandatory_synergy_size and selected_school:
            matching_synergies = [b for b in synergy_bonds if len(b) == mandatory_synergy_size]
            if matching_synergies:
                forced_synergy_bond = random.choice(matching_synergies)
                if forced_synergy_bond in synergy_bonds:
                    synergy_bonds.remove(forced_synergy_bond)
                chosen_bonds.append(forced_synergy_bond)
                remaining_slots -= mandatory_synergy_size

        # 2. Fill remaining slots with same-school synergy bonds if forced
        if remaining_slots > 0 and selected_school:
            taken_synergy = synergy_bonds[:remaining_slots]
            chosen_bonds.extend(taken_synergy)
            remaining_slots -= len(taken_synergy)

        # 3. Fill absolute remainder with other bonds only if school synergy isn't forced
        if remaining_slots > 0 and not selected_school:
            taken_others = other_bonds[:remaining_slots]
            chosen_bonds.extend(taken_others)
            remaining_slots -= len(taken_others)

        for b_group in chosen_bonds:
            for cid in b_group:
                forced_card_ids.add(cid)

    opponent_lineup = {}
    opponent_cards_list = []

    synergy_slots_filled = 0
    assigned_card_ids = set()

    for slot in STARTING_SLOTS:
        required_position = POSITION_MAPPING[slot]
        chosen_card = None

        # Try to place a forced bond card matching this position first
        for cid in forced_card_ids:
            card = CARDS_BY_ID.get(cid)
            if card and card["position"] == required_position and cid not in assigned_card_ids:
                chosen_card = card
                assigned_card_ids.add(cid)
                break

        # Prioritize synergy school for matching positions
        if not chosen_card and selected_school and synergy_slots_filled < MIN_SYNERGY_COUNT:
            school_pos_cards = [
                c for c in CARDS_BY_ID.values()
                if c["school"] == selected_school
                and c["position"] == required_position
                and c["rarity"] in allowed_rarities
                and c["id"] not in assigned_card_ids
            ]
            if school_pos_cards:
                chosen_card = random.choice(school_pos_cards)
                assigned_card_ids.add(chosen_card["id"])
                synergy_slots_filled += 1

        # Fallback to general allowed rarities & positions
        if not chosen_card:
            eligible_cards = []
            for rarity in allowed_rarities:
                for cid in CARDS_BY_RARITY.get(rarity, []):
                    card = CARDS_BY_ID.get(cid)
                    if card and card["position"] == required_position and card["id"] not in assigned_card_ids:
                        eligible_cards.append(card)

            if eligible_cards:
                chosen_card = random.choice(eligible_cards)
                assigned_card_ids.add(chosen_card["id"])

        # Ultimate fallback
        if not chosen_card:
            fallback_cards = [
                CARDS_BY_ID[cid] for cid in CARDS_BY_RARITY.get("R", [])
                if CARDS_BY_ID[cid]["position"] == required_position
            ]
            chosen_card = random.choice(fallback_cards)

        card_level = random.randint(min_lvl, max_lvl)
        card_resonance = random.randint(min_res, max_res)
        card_info = _build_opponent_card_info(chosen_card, level=card_level, resonance=card_resonance)
        opponent_lineup[slot] = card_info
        opponent_cards_list.append(card_info)

    # 3. Optional Pinch Server Evaluation (Moved outside starting slots loop)
    if has_pinch_server:
        ps_candidates = [
            CARDS_BY_ID[cid] for rarity in allowed_rarities
            for cid in CARDS_BY_RARITY.get(rarity, [])
            if cid not in assigned_card_ids
        ]

        if ps_candidates:
            chosen_ps_card = random.choice(ps_candidates)

            ps_level = random.randint(min_lvl, max_lvl)
            ps_resonance = random.randint(min_res, max_res)
            ps_scaled_stats = calculate_card_stats(
                base_stats=chosen_ps_card["base_stats"],
                level=ps_level,
                rarity=chosen_ps_card["rarity"],
                resonance=ps_resonance
            )

            eligible_starting_slots = [
                (s_name, s_data) for s_name, s_data in opponent_lineup.items()
                if s_data["position"] == "MB"
            ]

            if eligible_starting_slots:
                weakest_slot, weakest_data = min(
                    eligible_starting_slots,
                    key=lambda item: item[1]["scaled_stats"]["serve"]
                )

                if ps_scaled_stats["serve"] > weakest_data["scaled_stats"]["serve"]:
                    ps_card_info = _build_opponent_card_info(chosen_ps_card, level=ps_level, resonance=ps_resonance)
                    opponent_lineup["pinch_server"] = ps_card_info
                    opponent_cards_list.append(ps_card_info)

    return {
        "lineup": opponent_lineup,
        "cards_list": opponent_cards_list
    }