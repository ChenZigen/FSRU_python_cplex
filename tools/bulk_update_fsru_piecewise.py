import json
import re
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parents[1]
PIECEWISE_DIR = BASE_DIR / "frsu_PieceWise_data"
REF_FILE = PIECEWISE_DIR / "P30S3M4.json"


def parse_scale_factors(filename: str):
    """Parse n (multiple of 4 from M-suffix) and m (shrink by P-prefix).

    - n = M/4, where M is the number after 'M' in filename
    - m: P30 -> 1, P60 -> 2, P120 -> 4
    """
    # Extract P value between 'P' and 'S'
    m1 = re.search(r"P(\d+)S", filename, re.IGNORECASE)
    if not m1:
        raise ValueError(f"Cannot parse P-value from filename: {filename}")
    p_val = int(m1.group(1))

    # Extract M value after 'M'
    m2 = re.search(r"M(\d+)", filename, re.IGNORECASE)
    if not m2:
        raise ValueError(f"Cannot parse M-value from filename: {filename}")
    M_val = int(m2.group(1))

    n = M_val // 4
    if n * 4 != M_val:
        raise ValueError(f"M-value {M_val} is not a multiple of 4 in {filename}")

    if p_val == 30:
        m = 1
    elif p_val == 60:
        m = 2
    elif p_val == 120:
        m = 4
    else:
        raise ValueError(f"Unsupported P-value {p_val} in {filename} (expected 30/60/120)")

    return n, m


def load_json(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: dict):
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def extract_ref_block(ref_params: dict):
    """Extract the FSRU block (top-level keys and nested fsru object) from the reference params."""
    keys_top = [
        "fsru_enable",
        "fsru_Rmax",
        "fsru_I0",
        "fsru_Imax",
        "fsru_s",
        "fsru_cbov",
    ]

    ref_block = {k: ref_params[k] for k in keys_top if k in ref_params}
    if "fsru" in ref_params and isinstance(ref_params["fsru"], dict):
        ref_block["fsru"] = ref_params["fsru"].copy()
    else:
        raise KeyError("Reference params.fsru missing or not a dict")

    # Sanity keys expected inside nested fsru
    for k in ["enable", "Rmax", "I0", "Imax", "s"]:
        if k not in ref_block["fsru"]:
            raise KeyError(f"Reference params.fsru missing key: {k}")

    return ref_block


def remove_existing_fsru(params: dict):
    """Remove any existing FSRU-related keys and bucket/S lists from params."""
    to_remove = [
        "fsru_enable",
        "fsru_bucket_hours",
        "fsru_bucket_count",
        "fsru_bucket_edges",
        "fsru_Rmax",
        "fsru_I0",
        "fsru_Imax",
        "fsru_S",
        "fsru_s",
        "fsru_cbov",
        "fsru",  # nested object will be replaced in full
    ]
    for k in to_remove:
        if k in params:
            del params[k]


def apply_block_and_scale(params: dict, block: dict, n: int, m: int):
    """Copy the reference block into params and apply scaling rules.

    Step 2: Multiply by n for top-level fsru_Rmax, fsru_I0, fsru_Imax, fsru_s
            and nested fsru.Rmax, fsru.I0, fsru.Imax, fsru.s
    Step 3: Shrink by m (multiply by 1/m) ONLY for Rmax and s (top-level and nested).
    """
    # Deep-copy the block per file to avoid cross-file mutation of nested dicts
    import copy
    block_local = copy.deepcopy(block)
    for k, v in block_local.items():
        params[k] = v

    # Convenience
    def as_float(x):
        return float(x)

    # Top-level scaling
    params["fsru_Rmax"] = as_float(params["fsru_Rmax"]) * n / m
    params["fsru_s"] = as_float(params["fsru_s"]) * n / m
    params["fsru_I0"] = as_float(params["fsru_I0"]) * n
    params["fsru_Imax"] = as_float(params["fsru_Imax"]) * n

    # Nested scaling
    if "fsru" not in params or not isinstance(params["fsru"], dict):
        raise KeyError("params.fsru missing after copy")
    fsru = params["fsru"]
    fsru["Rmax"] = as_float(fsru["Rmax"]) * n / m
    fsru["s"] = as_float(fsru["s"]) * n / m
    fsru["I0"] = as_float(fsru["I0"]) * n
    fsru["Imax"] = as_float(fsru["Imax"]) * n

    # Keep enable/cbov unchanged; ignore bucket/S legacy fields by design


def process_file(path: Path, ref_block: dict):
    data = load_json(path)
    if "params" not in data or not isinstance(data["params"], dict):
        raise KeyError(f"Missing 'params' in {path}")
    params = data["params"]

    n, m = parse_scale_factors(path.name)

    # Remove existing, then apply reference and scale
    remove_existing_fsru(params)
    apply_block_and_scale(params, ref_block, n=n, m=m)

    save_json(path, data)
    return n, m


def main():
    # Load reference block
    ref_data = load_json(REF_FILE)
    if "params" not in ref_data or not isinstance(ref_data["params"], dict):
        raise KeyError("Reference file missing 'params'")
    ref_block = extract_ref_block(ref_data["params"])

    # Iterate all JSONs in piecewise dir (excluding reference)
    files = sorted(PIECEWISE_DIR.glob("*.json"))
    updated = []
    for f in files:
        if f.name.lower() == "p30s3m4.json":
            continue
        n, m = process_file(f, ref_block)
        updated.append((f.name, n, m))

    # Report
    print("Updated files (name, n, m):")
    for name, n, m in updated:
        print(f"  {name}: n={n}, m={m}")


if __name__ == "__main__":
    main()