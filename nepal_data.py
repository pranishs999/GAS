import json
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parent / "data" / "nepal_locations.json"

with DATA_PATH.open("r", encoding="utf-8") as f:
    NEPAL_LOCATIONS_DATA = json.load(f)

PROVINCES = NEPAL_LOCATIONS_DATA["provinces"]
DISTRICTS = NEPAL_LOCATIONS_DATA["districts"]
LOCAL_LEVELS = NEPAL_LOCATIONS_DATA["local_levels"]

PROVINCES_BY_ID = {int(p["id"]): p for p in PROVINCES}
DISTRICTS_BY_ID = {int(d["id"]): d for d in DISTRICTS}
LOCAL_LEVELS_BY_ID = {int(ll["id"]): ll for ll in LOCAL_LEVELS}


def get_compact_locations_payload() -> dict:
    """Return a compact, bilingual payload for client-side cascading dropdowns."""
    return {
        "meta": NEPAL_LOCATIONS_DATA["meta"],
        "provinces": [
            {
                "id": p["id"],
                "en": p["name_en"],
                "ne": p["name_ne"],
            }
            for p in PROVINCES
        ],
        "districts": [
            {
                "id": d["id"],
                "pid": d["province_id"],
                "en": d["name_en"],
                "ne": d["name_ne"],
            }
            for d in DISTRICTS
        ],
        "localLevels": [
            {
                "id": ll["id"],
                "did": ll["district_id"],
                "pid": ll["province_id"],
                "en": ll["full_name_en"],
                "ne": ll["full_name_ne"],
                "ten": ll["type_en"],
                "tne": ll["type_ne"],
                "w": ll["ward_count"],
            }
            for ll in LOCAL_LEVELS
        ],
    }


def validate_nepal_location(prefix: str, form_data: dict, errors: list[str]) -> dict | None:
    """Validate either cascading Nepal location selection or manual complete address entry."""
    label = "Pickup" if prefix == "pickup" else "Destination"
    mode = (form_data.get(f"{prefix}_mode") or "choose").strip().lower()

    if mode == "manual":
        manual_addr = (form_data.get(f"{prefix}_manual") or "").strip()
        if len(manual_addr) < 3 or len(manual_addr) > 400:
            errors.append(
                f"Please enter a complete {label} address (between 3 and 400 characters)."
            )
            return None
        return {
            "province": None,
            "district": None,
            "local_level": None,
            "ward": None,
            "tole": None,
            "formatted": manual_addr,
        }

    province_raw = (form_data.get(f"{prefix}_province_id") or "").strip()
    district_raw = (form_data.get(f"{prefix}_district_id") or "").strip()
    local_level_raw = (form_data.get(f"{prefix}_local_level_id") or "").strip()
    ward_raw = (form_data.get(f"{prefix}_ward") or "").strip()
    tole = (form_data.get(f"{prefix}_tole") or "").strip()

    province = PROVINCES_BY_ID.get(int(province_raw)) if province_raw.isdigit() else None
    if not province:
        errors.append(f"Please select a valid {label} Province.")
        return None

    district = DISTRICTS_BY_ID.get(int(district_raw)) if district_raw.isdigit() else None
    if not district or district["province_id"] != province["id"]:
        errors.append(f"Please select a valid {label} District belonging to {province['name_en']}.")
        return None

    local_level = LOCAL_LEVELS_BY_ID.get(int(local_level_raw)) if local_level_raw.isdigit() else None
    if not local_level or local_level["district_id"] != district["id"]:
        errors.append(
            f"Please select a valid {label} Municipality / Rural Municipality in {district['name_en']}."
        )
        return None

    ward = int(ward_raw) if ward_raw.isdigit() else None
    if ward is None or ward < 1 or ward > local_level["ward_count"]:
        errors.append(
            f"Please select a valid {label} Ward Number (1–{local_level['ward_count']}) for {local_level['full_name_en']}."
        )
        return None

    if len(tole) < 2 or len(tole) > 200:
        errors.append(f"Please enter a valid {label} Exact Location / Tole / Chowk (at least 2 characters).")
        return None

    province_str = f"{province['name_en']} ({province['name_ne']})"
    district_str = f"{district['name_en']} ({district['name_ne']})"
    local_level_str = f"{local_level['full_name_en']} ({local_level['full_name_ne']})"
    formatted_full = (
        f"{tole}, Ward {ward}, {local_level['full_name_en']}, "
        f"{district['name_en']}, {province['name_en']}"
    )

    return {
        "province": province_str,
        "district": district_str,
        "local_level": local_level_str,
        "ward": ward,
        "tole": tole,
        "formatted": formatted_full,
    }
