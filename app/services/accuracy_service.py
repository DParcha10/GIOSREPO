"""Checkpoint accuracy reports for drone products, to the ASPRS standard.

A checkpoint is a surveyed ground point that was *not* used to georeference the
survey. Tiepoint compares the finished products against those points:

* vertical error: the DSM (or DTM) is sampled at each checkpoint's surveyed X/Y
  and compared with its surveyed Z. This is automatic.
* horizontal error: the user marks where each checkpoint target appears in the
  orthophoto, and that position is compared with the surveyed X/Y.

Statistics and wording follow the ASPRS Positional Accuracy Standards for
Digital Geospatial Data, Edition 2 (2023, Version 2.0 2024):

* RMSE_H1 = sqrt(RMSE_x^2 + RMSE_y^2) from the product-to-checkpoint differences;
  RMSE_H = sqrt(RMSE_H1^2 + RMSE_H2^2), where RMSE_H2 is the surveyor's reported
  accuracy of the checkpoints themselves (section 7.12). Same for vertical.
* RMSE_3D = sqrt(RMSE_H^2 + RMSE_V^2).
* An accuracy class is "#-cm": RMSE <= # cm. Orthoimagery seamline mismatch may
  be up to 2 x #.
* At least 30 checkpoints (section 7.14); checkpoints at least twice as accurate
  as the product (section 7.13). Edition 2 dropped the 95% confidence figures.
"""
from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

STANDARD_NAME = (
    "ASPRS Positional Accuracy Standards for Digital Geospatial Data, Edition 2 (2023), Version 2.0 (2024)"
)
STANDARD_SHORT = "ASPRS Positional Accuracy Standards for Digital Geospatial Data, Edition 2 (2023)"
MIN_CHECKPOINTS = 30
MIN_CONTROL_POINTS = 3

# The standard allows any "#-cm" class. These are the round classes Tiepoint reports
# when the user has not named a target class.
COMMON_CLASSES_CM = [
    0.5, 1.0, 1.25, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 7.5, 10.0, 12.5, 15.0, 20.0, 25.0,
    30.0, 40.0, 50.0, 75.0, 100.0, 150.0, 200.0, 300.0, 500.0, 1000.0,
]

_UTM_RE = re.compile(r"^\s*WGS\s*-?\s*84\s+UTM\s+(\d{1,2})\s*([NS])\s*$", re.IGNORECASE)


class AccuracyError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Coordinate systems
# ---------------------------------------------------------------------------
def parse_crs(text: str):
    """Read a coordinate system the way OpenDroneMap's gcp_list.txt header allows:
    ``EPSG:32611``, ``WGS84 UTM 11N`` or a PROJ string."""
    from pyproj import CRS

    text = (text or "").strip()
    if not text:
        raise AccuracyError("A coordinate system is needed, such as EPSG:32611.")
    m = _UTM_RE.match(text)
    if m:
        zone, hemi = int(m.group(1)), m.group(2).upper()
        if not 1 <= zone <= 60:
            raise AccuracyError(f"UTM zone {zone} does not exist.")
        return CRS.from_epsg((32600 if hemi == "N" else 32700) + zone)
    try:
        return CRS.from_user_input(text)
    except Exception as exc:
        raise AccuracyError(f"Could not read the coordinate system {text!r}.") from exc


def _linear_unit_to_m(crs) -> float:
    try:
        factor = crs.axis_info[0].unit_conversion_factor
        return float(factor) if factor else 1.0
    except Exception:
        return 1.0


def _transformer(src, dst):
    from pyproj import Transformer

    return Transformer.from_crs(src, dst, always_xy=True)


# ---------------------------------------------------------------------------
# Input files
# ---------------------------------------------------------------------------
def _read_lines(path: str) -> List[str]:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            return [ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    except UnicodeDecodeError as exc:
        raise AccuracyError("The file is not plain text.") from exc


def split_gcp_file(src_path: str, checkpoint_names: Iterable[str], control_out_path: str) -> Dict[str, Any]:
    """Take the named points out of an ODM ``gcp_list.txt`` so they stay independent.

    Writes the remaining control lines to ``control_out_path`` (that is the file sent
    to OpenDroneMap) and returns the withheld checkpoints with their surveyed
    coordinates, plus the control points' coordinates so later checks can make sure
    a checkpoint was not also used as control.
    """
    wanted = {n.strip() for n in checkpoint_names if n and n.strip()}
    lines = _read_lines(src_path)
    if len(lines) < 2:
        raise AccuracyError("The GCP file needs a coordinate system line and at least one GCP line.")
    header = lines[0]
    crs = parse_crs(header)

    control_lines: List[str] = []
    checkpoints: Dict[str, Dict[str, Any]] = {}
    control: Dict[str, Dict[str, float]] = {}
    unnamed = 0
    for n, line in enumerate(lines[1:], start=2):
        cols = line.split()
        if len(cols) < 6:
            raise AccuracyError(f"GCP file line {n} has {len(cols)} columns; expected geo_x geo_y geo_z im_x im_y image_name [gcp_name].")
        try:
            gx, gy, gz = (float(c) for c in cols[:3])
        except ValueError as exc:
            raise AccuracyError(f"GCP file line {n} has a non-numeric coordinate.") from exc
        name = cols[6] if len(cols) > 6 else None
        if name is None:
            unnamed += 1
        if name is not None and name in wanted:
            prev = checkpoints.get(name)
            if prev and (abs(prev["x"] - gx) > 1e-3 or abs(prev["y"] - gy) > 1e-3 or abs(prev["z"] - gz) > 1e-3):
                raise AccuracyError(f"Point {name} has two different surveyed coordinates in the GCP file.")
            checkpoints[name] = {"name": name, "x": gx, "y": gy, "z": gz}
            continue
        control_lines.append(line)
        key = name or f"{gx:.3f},{gy:.3f},{gz:.3f}"
        control[key] = {"x": gx, "y": gy, "z": gz}

    if wanted and unnamed:
        raise AccuracyError(
            "To mark checkpoints by name, every line of the GCP file needs a point name in the 7th column."
        )
    missing = sorted(wanted - set(checkpoints))
    if missing:
        raise AccuracyError(f"These checkpoint names are not in the GCP file: {', '.join(missing)}.")
    if wanted and len(control) < MIN_CONTROL_POINTS:
        raise AccuracyError(
            f"Only {len(control)} control points would be left to georeference the survey; "
            f"keep at least {MIN_CONTROL_POINTS} (OpenDroneMap recommends 5 or more) and use the rest as checkpoints."
        )

    with open(control_out_path, "w", encoding="utf-8") as fh:
        fh.write(header + "\n")
        for line in control_lines:
            fh.write(line + "\n")

    return {
        "crs": header,
        "crs_wkt": crs.to_wkt(),
        "checkpoints": sorted(checkpoints.values(), key=lambda p: p["name"]),
        "control_points": [dict(name=k, **v) for k, v in control.items()],
    }


def parse_checkpoint_file(path: str) -> Dict[str, Any]:
    """Read a checkpoint list: first line the coordinate system, then one point per
    line as ``name x y z`` (spaces, tabs or commas). A header row such as
    ``name,x,y,z`` is skipped."""
    lines = _read_lines(path)
    if len(lines) < 2:
        raise AccuracyError("The checkpoint file needs a coordinate system line and at least one point.")
    header = lines[0].strip().strip(",")
    parse_crs(header)
    points: Dict[str, Dict[str, Any]] = {}
    for n, line in enumerate(lines[1:], start=2):
        cols = [c for c in re.split(r"[,\s;]+", line) if c]
        if len(cols) < 4:
            raise AccuracyError(f"Checkpoint file line {n} should be: name x y z.")
        try:
            x, y, z = float(cols[1]), float(cols[2]), float(cols[3])
        except ValueError:
            if n == 2:  # column titles
                continue
            raise AccuracyError(f"Checkpoint file line {n} has a non-numeric coordinate.")
        name = cols[0]
        if name in points:
            raise AccuracyError(f"Checkpoint {name} is listed twice.")
        points[name] = {"name": name, "x": x, "y": y, "z": z}
    if not points:
        raise AccuracyError("The checkpoint file has no points.")
    return {"crs": header, "checkpoints": sorted(points.values(), key=lambda p: p["name"])}


def find_dependent_checkpoints(
    checkpoints: Sequence[Dict[str, Any]],
    control_points: Sequence[Dict[str, Any]],
    tolerance_m: float = 0.05,
) -> List[str]:
    """Names of checkpoints that match a control point by name or position (same CRS),
    so they were used to georeference the survey and can't test it."""
    out = []
    ctrl_names = {str(c.get("name")) for c in control_points if c.get("name")}
    for cp in checkpoints:
        if cp["name"] in ctrl_names:
            out.append(cp["name"])
            continue
        for c in control_points:
            if math.hypot(cp["x"] - c["x"], cp["y"] - c["y"]) <= tolerance_m and abs(cp["z"] - c["z"]) <= tolerance_m:
                out.append(cp["name"])
                break
    return out


# ---------------------------------------------------------------------------
# Raster sampling
# ---------------------------------------------------------------------------
def sample_raster(path: str, x: float, y: float) -> Optional[float]:
    """Bilinear value of band 1 at (x, y) in the raster's own CRS. Falls back to the
    nearest pixel next to nodata; None outside the raster or on nodata."""
    import rasterio
    from rasterio.windows import Window

    with rasterio.open(path) as src:
        col_f, row_f = ~src.transform @ (x, y)
        if not (0 <= col_f < src.width and 0 <= row_f < src.height):
            return None
        nodata = src.nodata
        fc, fr = col_f - 0.5, row_f - 0.5
        c0, r0 = int(math.floor(fc)), int(math.floor(fr))
        win = Window(c0, r0, 2, 2)
        data = src.read(1, window=win, boundless=True, fill_value=np.nan if nodata is None else nodata,
                        out_dtype="float64")
        invalid = ~np.isfinite(data)
        if nodata is not None:
            invalid |= data == nodata
        tx, ty = fc - c0, fr - r0
        if not invalid.any():
            top = data[0, 0] * (1 - tx) + data[0, 1] * tx
            bot = data[1, 0] * (1 - tx) + data[1, 1] * tx
            return float(top * (1 - ty) + bot * ty)
        ni, nj = int(round(ty)), int(round(tx))
        if invalid[ni, nj]:
            return None
        return float(data[ni, nj])


def raster_crs(path: str):
    import rasterio

    with rasterio.open(path) as src:
        return src.crs


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------
def _rmse(values: Sequence[float]) -> float:
    arr = np.asarray(values, dtype=float)
    return float(np.sqrt(np.mean(arr ** 2))) if arr.size else 0.0


def _cm(v: Optional[float]) -> Optional[float]:
    return None if v is None else round(float(v) * 100.0, 2)


def class_for(rmse_cm: float) -> Optional[float]:
    for c in COMMON_CLASSES_CM:
        if rmse_cm <= c + 1e-9:
            return c
    return None


def _fmt_cm(v: Optional[float]) -> str:
    if v is None:
        return "n/a"
    return f"{v:.2f}".rstrip("0").rstrip(".") if v < 100 else f"{v:.1f}"


def _axis_stats(errors_m: Sequence[float]) -> Dict[str, float]:
    arr = np.asarray(errors_m, dtype=float)
    return {
        "rmse_cm": _cm(_rmse(arr)),
        "mean_cm": _cm(float(arr.mean())),
        "std_cm": _cm(float(arr.std(ddof=1)) if arr.size > 1 else 0.0),
        "max_abs_cm": _cm(float(np.abs(arr).max())),
    }


def _combined(product_cm: float, survey_cm: Optional[float]) -> float:
    return round(math.sqrt(product_cm ** 2 + (survey_cm or 0.0) ** 2), 2)


def _horizontal_statement(n: int, class_cm: float, rmse_cm: float) -> str:
    if n >= MIN_CHECKPOINTS:
        return (
            f"This data set was tested to meet {STANDARD_SHORT} for a {_fmt_cm(class_cm)} (cm) RMSEH "
            f"Horizontal Positional Accuracy Class. The tested horizontal positional accuracy was found to be "
            f"RMSEH = {_fmt_cm(rmse_cm)} cm."
        )
    return (
        f"This data set was tested to meet {STANDARD_SHORT} for a {_fmt_cm(class_cm)} (cm) RMSEH "
        f"Horizontal Positional Accuracy Class. Although the Standards call for a minimum of thirty (30) "
        f"checkpoints, this test was performed using ONLY {n} checkpoints. The tested horizontal positional "
        f"accuracy was found to be RMSEH = {_fmt_cm(rmse_cm)} cm using the reduced number of checkpoints."
    )


def _vertical_statement(n: int, class_cm: float, rmse_cm: float) -> str:
    if n >= MIN_CHECKPOINTS:
        return (
            f"This data set was tested to meet {STANDARD_SHORT} for a {_fmt_cm(class_cm)} (cm) RMSEV "
            f"Vertical Accuracy Class. The Non-Vegetated Vertical Accuracy (NVA) was found to be "
            f"RMSEV = {_fmt_cm(rmse_cm)} cm."
        )
    return (
        f"This data set was tested to meet {STANDARD_SHORT} for a {_fmt_cm(class_cm)} (cm) RMSEV "
        f"Vertical Accuracy Class. Although the Standards call for a minimum of thirty (30) checkpoints, this "
        f"test was performed using ONLY {n} checkpoints. The tested vertical positional accuracy was found to be "
        f"RMSEV = {_fmt_cm(rmse_cm)} cm using the reduced number of checkpoints in the NVA tested area."
    )


def compute_report(
    checkpoints: Sequence[Dict[str, Any]],
    checkpoint_crs: str,
    measurements: Optional[Dict[str, Dict[str, float]]] = None,
    ortho_path: Optional[str] = None,
    dem_path: Optional[str] = None,
    surface: str = "dsm",
    survey_rmse_h_cm: Optional[float] = None,
    survey_rmse_v_cm: Optional[float] = None,
    target_h_class_cm: Optional[float] = None,
    target_v_class_cm: Optional[float] = None,
    dependent_names: Sequence[str] = (),
    independence_known: bool = False,
    task_id: Optional[str] = None,
    project_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the accuracy report. ``measurements`` maps checkpoint name to where the
    user marked it on the orthophoto, as ``{"x":..., "y":...}`` in the product CRS."""
    measurements = measurements or {}
    if not checkpoints:
        raise AccuracyError("No checkpoints have been given for this survey.", status_code=404)

    cp_crs = parse_crs(checkpoint_crs)
    product_crs = None
    for p in (ortho_path, dem_path):
        if p:
            product_crs = raster_crs(p)
            if product_crs:
                break
    if product_crs is None:
        raise AccuracyError("The survey has no georeferenced product to test.", status_code=409)

    from pyproj import CRS

    prod = CRS.from_user_input(product_crs.to_wkt())
    # Errors are measured in metres in a projected CRS: the product's own when it is
    # projected, otherwise the UTM zone at the checkpoints.
    if prod.is_projected:
        work = prod
    else:
        to_ll = _transformer(cp_crs, "EPSG:4326")
        lons, lats = zip(*(to_ll.transform(c["x"], c["y"]) for c in checkpoints))
        lon, lat = float(np.mean(lons)), float(np.mean(lats))
        work = CRS.from_epsg((32600 if lat >= 0 else 32700) + int((lon + 180) // 6) + 1)
    cp_to_work = _transformer(cp_crs, work)
    cp_to_prod = _transformer(cp_crs, prod)
    prod_to_work = _transformer(prod, work)
    unit = _linear_unit_to_m(work)
    z_unit = _linear_unit_to_m(cp_crs) if cp_crs.is_projected else 1.0

    dependent = set(dependent_names)
    rows: List[Dict[str, Any]] = []
    dx, dy, dz = [], [], []
    for cp in checkpoints:
        name = cp["name"]
        sx, sy = cp_to_work.transform(cp["x"], cp["y"])
        px, py = cp_to_prod.transform(cp["x"], cp["y"])
        row: Dict[str, Any] = {
            "name": name,
            "surveyed": {"x": cp["x"], "y": cp["y"], "z": cp["z"]},
            "measured": None,
            "model_z": None,
            "dx_cm": None, "dy_cm": None, "dh_cm": None, "dz_cm": None,
            "used_horizontal": False, "used_vertical": False,
            "note": None,
        }
        if name in dependent:
            row["note"] = "Also used as a control point, so it can't test the survey. Left out."
            rows.append(row)
            continue
        m = measurements.get(name)
        if m is not None:
            mx, my = prod_to_work.transform(m["x"], m["y"])
            ex, ey = (mx - sx) * unit, (my - sy) * unit
            row.update(measured={"x": m["x"], "y": m["y"]}, dx_cm=_cm(ex), dy_cm=_cm(ey),
                       dh_cm=_cm(math.hypot(ex, ey)), used_horizontal=True)
            dx.append(ex)
            dy.append(ey)
        if dem_path:
            z = sample_raster(dem_path, px, py)
            if z is None:
                row["note"] = f"Outside the {surface.upper()} or on a gap in it, so no vertical check."
            else:
                ez = z - cp["z"] * z_unit
                row.update(model_z=round(z, 4), dz_cm=_cm(ez), used_vertical=True)
                dz.append(ez)
        rows.append(row)

    warnings: List[str] = []
    checks: List[Dict[str, Any]] = []

    horizontal: Dict[str, Any] = {"count": len(dx)}
    if dx:
        sx_ = _axis_stats(dx)
        sy_ = _axis_stats(dy)
        h1 = round(math.sqrt(sx_["rmse_cm"] ** 2 + sy_["rmse_cm"] ** 2), 2)
        rmse_h = _combined(h1, survey_rmse_h_cm)
        cls = target_h_class_cm if target_h_class_cm else class_for(rmse_h)
        horizontal.update(
            x=sx_, y=sy_, rmse_h1_cm=h1, survey_rmse_h2_cm=survey_rmse_h_cm, rmse_h_cm=rmse_h,
            max_radial_cm=_cm(max(math.hypot(a, b) for a, b in zip(dx, dy))),
            accuracy_class_cm=cls,
            class_source="target" if target_h_class_cm else "smallest listed class met",
            meets_class=(rmse_h <= cls + 1e-9) if cls else False,
            seamline_mismatch_limit_cm=round(2 * cls, 2) if cls else None,
        )
        if cls and horizontal["meets_class"]:
            horizontal["statement"] = _horizontal_statement(len(dx), cls, rmse_h)
        else:
            horizontal["statement"] = (
                f"The tested horizontal positional accuracy was found to be RMSEH = {_fmt_cm(rmse_h)} cm"
                + (f", which does not meet the {_fmt_cm(cls)} (cm) class." if cls else ".")
            )
    else:
        horizontal["status"] = "needs_measurements"
        horizontal["statement"] = (
            "Horizontal accuracy is not tested yet: mark where each checkpoint target appears on the orthophoto."
        )

    vertical: Dict[str, Any] = {"count": len(dz), "surface": surface}
    if dz:
        sz = _axis_stats(dz)
        rmse_v = _combined(sz["rmse_cm"], survey_rmse_v_cm)
        cls = target_v_class_cm if target_v_class_cm else class_for(rmse_v)
        vertical.update(
            z=sz, rmse_v1_cm=sz["rmse_cm"], survey_rmse_v2_cm=survey_rmse_v_cm, rmse_v_cm=rmse_v,
            accuracy_class_cm=cls,
            class_source="target" if target_v_class_cm else "smallest listed class met",
            meets_class=(rmse_v <= cls + 1e-9) if cls else False,
        )
        if cls and vertical["meets_class"]:
            vertical["statement"] = _vertical_statement(len(dz), cls, rmse_v)
        else:
            vertical["statement"] = (
                f"The tested vertical positional accuracy was found to be RMSEV = {_fmt_cm(rmse_v)} cm"
                + (f", which does not meet the {_fmt_cm(cls)} (cm) class." if cls else ".")
            )
        if abs(sz["mean_cm"]) > 2 * max(sz["std_cm"], 1e-6) / math.sqrt(max(len(dz), 1)) and abs(sz["mean_cm"]) > 0.5 * sz["rmse_cm"]:
            warnings.append(
                f"The elevations are offset by {_fmt_cm(sz['mean_cm'])} cm on average. A constant offset like this "
                "often means the checkpoints and the survey use different vertical datums (for example ellipsoid "
                "height against orthometric height) or a wrong antenna height."
            )
    else:
        vertical["status"] = "no_elevation_model" if not dem_path else "no_samples"
        vertical["statement"] = "Vertical accuracy was not tested: no checkpoint fell on the elevation model."

    rmse_3d = None
    if dx and dz:
        rmse_3d = round(math.sqrt(horizontal["rmse_h_cm"] ** 2 + vertical["rmse_v_cm"] ** 2), 2)

    # --- checks against the standard -----------------------------------
    n_tested = max(len(dx), len(dz))
    checks.append({
        "id": "checkpoint_count",
        "label": f"At least {MIN_CHECKPOINTS} checkpoints (section 7.14)",
        "passed": n_tested >= MIN_CHECKPOINTS,
        "detail": f"{n_tested} checkpoint(s) tested.",
    })
    if not independence_known and not dependent:
        checks.append({
            "id": "independent",
            "label": "Checkpoints were not used as control",
            "passed": None,
            "detail": "Tiepoint can't tell: these checkpoints were added after processing and no control list was kept.",
        })
    else:
        checks.append({
            "id": "independent",
            "label": "Checkpoints were not used as control",
            "passed": not dependent,
            "detail": ("Withheld from OpenDroneMap." if not dependent else
                       f"Left out because they were also control points: {', '.join(sorted(dependent))}."),
        })
    for axis, survey, product, target in (
        ("horizontal", survey_rmse_h_cm, horizontal.get("rmse_h1_cm"), target_h_class_cm),
        ("vertical", survey_rmse_v_cm, vertical.get("rmse_v1_cm"), target_v_class_cm),
    ):
        reference = target or product
        if reference is None:
            continue
        if survey is None:
            checks.append({
                "id": f"survey_accuracy_{axis}",
                "label": f"Checkpoint survey at least twice as accurate as the product, {axis} (section 7.13)",
                "passed": None,
                "detail": "Enter the surveyor's reported accuracy of the checkpoints; it is also added into the result.",
            })
        else:
            limit = reference / 2.0
            checks.append({
                "id": f"survey_accuracy_{axis}",
                "label": f"Checkpoint survey at least twice as accurate as the product, {axis} (section 7.13)",
                "passed": survey <= limit + 1e-9,
                "detail": f"Survey {_fmt_cm(survey)} cm against a limit of {_fmt_cm(limit)} cm.",
            })
    if survey_rmse_h_cm is None and dx:
        warnings.append("The checkpoint survey's own horizontal accuracy was not given, so RMSEH counts only the product's fit.")
    if survey_rmse_v_cm is None and dz:
        warnings.append("The checkpoint survey's own vertical accuracy was not given, so RMSEV counts only the product's fit.")

    outliers = []
    if len(dz) >= 3:
        rv = vertical["z"]["rmse_cm"]
        outliers += [r["name"] for r in rows if r["dz_cm"] is not None and abs(r["dz_cm"]) > 3 * rv]
    if len(dx) >= 3:
        rh = horizontal["rmse_h1_cm"]
        outliers += [r["name"] for r in rows if r["dh_cm"] is not None and r["dh_cm"] > 3 * rh]
    if outliers:
        warnings.append(
            "These checkpoints have errors over three times the RMSE: " + ", ".join(sorted(set(outliers)))
            + ". Check the target identification and survey before removing any; the standard asks for a reason "
            "for every point left out."
        )

    return {
        "standard": STANDARD_NAME,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "task_id": task_id,
        "project_name": project_name,
        "checkpoint_crs": checkpoint_crs,
        "product_crs": prod.to_string(),
        "work_crs": work.to_string(),
        "checkpoint_count": len(checkpoints),
        "settings": {
            "surface": surface,
            "survey_rmse_h_cm": survey_rmse_h_cm,
            "survey_rmse_v_cm": survey_rmse_v_cm,
            "target_h_class_cm": target_h_class_cm,
            "target_v_class_cm": target_v_class_cm,
        },
        "horizontal": horizontal,
        "vertical": vertical,
        "rmse_3d_cm": rmse_3d,
        "checks": checks,
        "warnings": warnings,
        "points": rows,
        "notes": [
            "Errors are product minus survey.",
            "Vertical errors assume the checkpoints and the ground control share one vertical datum.",
            "Accuracy classes follow the standard's '#-cm' form; without a target class Tiepoint reports the "
            "smallest class in its list that the result meets.",
        ],
    }


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------
def report_csv(report: Dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["name", "survey_x", "survey_y", "survey_z", "measured_x", "measured_y", "model_z",
                "dx_cm", "dy_cm", "dh_cm", "dz_cm", "used_horizontal", "used_vertical", "note"])
    for r in report["points"]:
        m = r.get("measured") or {}
        s = r["surveyed"]
        w.writerow([r["name"], s["x"], s["y"], s["z"], m.get("x", ""), m.get("y", ""),
                    "" if r["model_z"] is None else r["model_z"],
                    *("" if r[k] is None else r[k] for k in ("dx_cm", "dy_cm", "dh_cm", "dz_cm")),
                    r["used_horizontal"], r["used_vertical"], r.get("note") or ""])
    return buf.getvalue()


def report_pdf(report: Dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=letter, leftMargin=0.7 * inch, rightMargin=0.7 * inch,
                            topMargin=0.7 * inch, bottomMargin=0.7 * inch,
                            title=f"Accuracy report {report.get('task_id') or ''}")
    small = styles["BodyText"].clone("small", fontSize=8.5, leading=11)
    story = [
        Paragraph("Positional accuracy report", styles["Title"]),
        Paragraph(f"{report.get('project_name') or ''} &middot; {report.get('task_id') or ''}", styles["Normal"]),
        Paragraph(f"Tested against: {report['standard']}", small),
        Paragraph(f"Generated {report['generated_at'][:19].replace('T', ' ')} UTC by Tiepoint", small),
        Spacer(1, 10),
    ]

    def stat_table(rows):
        t = Table(rows, hAlign="LEFT", colWidths=[2.6 * inch, 1.4 * inch])
        t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef5"))]))
        return t

    h, v = report["horizontal"], report["vertical"]
    story.append(Paragraph("Horizontal", styles["Heading2"]))
    if h.get("count"):
        story.append(stat_table([
            ["Statistic", "cm"],
            ["Checkpoints tested", str(h["count"])],
            ["RMSEx", _fmt_cm(h["x"]["rmse_cm"])], ["RMSEy", _fmt_cm(h["y"]["rmse_cm"])],
            ["RMSEH1 (product fit)", _fmt_cm(h["rmse_h1_cm"])],
            ["RMSEH2 (checkpoint survey)", _fmt_cm(h["survey_rmse_h2_cm"])],
            ["RMSEH", _fmt_cm(h["rmse_h_cm"])],
            ["Mean dx / dy", f"{_fmt_cm(h['x']['mean_cm'])} / {_fmt_cm(h['y']['mean_cm'])}"],
            ["Largest radial error", _fmt_cm(h["max_radial_cm"])],
            ["Accuracy class", _fmt_cm(h["accuracy_class_cm"])],
        ]))
    story += [Spacer(1, 4), Paragraph(h["statement"], small), Spacer(1, 8)]

    story.append(Paragraph(f"Vertical ({v.get('surface', 'dsm').upper()})", styles["Heading2"]))
    if v.get("count"):
        story.append(stat_table([
            ["Statistic", "cm"],
            ["Checkpoints tested", str(v["count"])],
            ["RMSEV1 (product fit)", _fmt_cm(v["rmse_v1_cm"])],
            ["RMSEV2 (checkpoint survey)", _fmt_cm(v["survey_rmse_v2_cm"])],
            ["RMSEV", _fmt_cm(v["rmse_v_cm"])],
            ["Mean dz", _fmt_cm(v["z"]["mean_cm"])],
            ["Std dev dz", _fmt_cm(v["z"]["std_cm"])],
            ["Largest |dz|", _fmt_cm(v["z"]["max_abs_cm"])],
            ["Accuracy class", _fmt_cm(v["accuracy_class_cm"])],
        ]))
    story += [Spacer(1, 4), Paragraph(v["statement"], small), Spacer(1, 8)]
    if report.get("rmse_3d_cm") is not None:
        story.append(Paragraph(f"RMSE3D = {_fmt_cm(report['rmse_3d_cm'])} cm", styles["Normal"]))

    story.append(Paragraph("Checks against the standard", styles["Heading2"]))
    for c in report["checks"]:
        mark = {True: "PASS", False: "FAIL", None: "UNKNOWN"}[c["passed"]]
        story.append(Paragraph(f"<b>{mark}</b> {c['label']}: {c['detail']}", small))
    for wtxt in report["warnings"]:
        story.append(Paragraph(f"Note: {wtxt}", small))

    story.append(Paragraph("Checkpoints", styles["Heading2"]))
    rows = [["Point", "dx", "dy", "dh", "dz", "Note"]]
    for r in report["points"]:
        rows.append([r["name"], *(_fmt_cm(r[k]) for k in ("dx_cm", "dy_cm", "dh_cm", "dz_cm")),
                     Paragraph(r.get("note") or "", small)])
    t = Table(rows, repeatRows=1, hAlign="LEFT",
              colWidths=[1.0 * inch, 0.65 * inch, 0.65 * inch, 0.65 * inch, 0.65 * inch, 3.0 * inch])
    t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef5"))]))
    story += [t, Spacer(1, 6), Paragraph("Errors in centimetres, product minus survey.", small)]
    for n in report.get("notes", []):
        story.append(Paragraph(n, small))
    story.append(Paragraph(f"Product CRS: {report['product_crs']}. Checkpoint CRS: {report['checkpoint_crs']}.", small))
    doc.build(story)
    return out.getvalue()
