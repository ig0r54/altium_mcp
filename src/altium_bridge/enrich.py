"""Enrich the raw read commands with schematic/board metadata that lives outside
altium_monkey's high-level JSON: power-port styles, net labels, free-text notes,
PCB rules and net classes.

Everything here is read-only and best-effort; a failure to read one stream must
never break a command, so each collector guards itself.
"""

from __future__ import annotations

from typing import Any

from .units import mils_to_mm

# PowerObjectStyle enum: 4/5/6 and 8/9 are ground symbols, 2/10 are rail bars.
_GROUND_STYLES = {4, 5, 6, 8, 9}
_RAIL_STYLES = {2, 10}


def _power_port_style_name(style: Any) -> str:
    return getattr(style, "name", None) or str(style)


def collect_schematic_meta(design: Any) -> dict[str, Any]:
    """Collect power-port / net-label / note information across all SchDocs.

    Returns ``{"power_ports": {element_id: {...}}, "net_labels": {...},
    "notes": [...], "texts": [...]}``.
    """
    power_ports: dict[str, dict[str, Any]] = {}
    net_labels: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    texts: list[str] = []

    for doc in getattr(design, "schdocs", []) or []:
        sheet = getattr(doc, "filepath", None)
        sheet_name = getattr(sheet, "name", None) or (str(sheet) if sheet else None)
        try:
            for port in doc.get_power_ports():
                style = _power_port_style_name(getattr(port, "style", None))
                power_ports[str(getattr(port, "unique_id", ""))] = {
                    "text": getattr(port, "text", None),
                    "style": style,
                    "sheet": sheet_name,
                }
        except Exception:
            pass
        try:
            for label in doc.get_net_labels():
                net_labels[str(getattr(label, "unique_id", ""))] = {
                    "text": getattr(label, "text", None),
                    "sheet": sheet_name,
                }
        except Exception:
            pass
        try:
            for note in getattr(doc, "notes", []) or []:
                text = getattr(note, "text", None)
                if text:
                    notes.append(str(text))
        except Exception:
            pass
        try:
            for text in getattr(doc, "text_strings", []) or []:
                value = getattr(text, "text", None)
                if value:
                    texts.append(str(value))
        except Exception:
            pass

    return {
        "power_ports": power_ports,
        "net_labels": net_labels,
        "notes": notes,
        "texts": texts,
    }


def _style_is_ground(style_name: str) -> bool:
    upper = style_name.upper()
    if "GND" in upper or "EARTH" in upper or "POWER" in upper and "GND" in upper:
        return True
    for token in ("GND_POWER", "GND_SIGNAL", "GND_EARTH"):
        if token in upper:
            return True
    return False


def annotate_net(
    net: dict[str, Any],
    meta: dict[str, Any],
    supply_nets: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Attach power-port styles, label texts and power-rail hints to one net."""
    ids = (net.get("graphical") or {}).get("power_ports") or []
    styles: list[str] = []
    texts: list[str] = []
    for element_id in ids:
        info = meta.get("power_ports", {}).get(element_id)
        if not info:
            continue
        styles.append(str(info.get("style")))
        if info.get("text"):
            texts.append(str(info["text"]))

    label_ids = (net.get("graphical") or {}).get("labels") or []
    labels = sorted(
        {
            str(meta["net_labels"][element_id]["text"])
            for element_id in label_ids
            if element_id in meta.get("net_labels", {})
            and meta["net_labels"][element_id].get("text")
        }
    )

    is_ramp = any(_style_is_ground(s) is False for s in styles) if styles else False
    supply = (supply_nets or {}).get(str(net.get("name")))

    net = dict(net)
    net["power_port_styles"] = styles
    net["power_port_texts"] = sorted(set(texts))
    net["labels"] = labels
    if styles:
        net["is_power_rail"] = bool(is_ramp)
        net["is_ground"] = all(_style_is_ground(s) for s in styles)
    if supply:
        net["supply_rule"] = supply
    elif labels:
        net["has_net_label"] = True
    return net


def collect_supply_rules(board: Any) -> dict[str, dict[str, Any]]:
    """Map net name -> supply-rule info (``SUPPLYNets`` rules reference a net)."""
    import re

    out: dict[str, dict[str, Any]] = {}
    for rule in getattr(board, "rules", []) or []:
        if type(rule).__name__ != "AltiumSupplyNetsRule":
            continue
        match = re.search(r"InNet\('([^']+)'\)", str(getattr(rule, "scope1_expression", "")))
        if not match:
            continue
        out[match.group(1)] = {
            "rule": getattr(rule, "name", None),
            "voltage_raw": getattr(rule, "voltage", None),
            "defined_by_sch": bool(getattr(rule, "defined_by_logical_document", False)),
            "enabled": bool(getattr(rule, "enabled", True)),
        }
    return out


def serialize_rule(rule: Any) -> dict[str, Any]:
    """Normalize an Altium PCB rule into a compact dict (geometry kept in mm)."""
    def g(name: str, default: Any = None) -> Any:
        return getattr(rule, name, default)

    item: dict[str, Any] = {
        "kind": g("rule_kind"),
        "name": g("name"),
        "enabled": bool(g("enabled", True)),
        "priority": g("priority"),
        "scope1": g("scope1_expression"),
        "scope2": g("scope2_expression"),
        "net_scope": g("net_scope"),
        "layer_kind": g("layer_kind"),
        "comment": g("comment"),
    }

    for raw_key, mm_key in (
        ("gap", "gap_mm"),
        ("generic_clearance", "clearance_mm"),
        ("minimum_width", "min_width_mm"),
        ("preferred_width", "pref_width_mm"),
        ("maximum_width", "max_width_mm"),
        ("minimum_hole_width", "min_hole_mm"),
        ("preferred_hole_width", "pref_hole_mm"),
        ("maximum_hole_width", "max_hole_mm"),
        ("minimum", "min_mm"),
        ("maximum", "max_mm"),
        ("minimum_limit", "min_limit_mm"),
        ("maximum_limit", "max_limit_mm"),
        ("preferred_gap", "pref_gap_mm"),
        ("max_uncoupled_length", "max_uncoupled_mm"),
    ):
        value = g(raw_key)
        if value in (None, ""):
            continue
        from .serialize import _parse_mils_str  # local import to avoid a cycle

        mm = mils_to_mm(_parse_mils_str(value))
        if mm is not None:
            item[mm_key] = mm
            item[f"{raw_key}_raw"] = value

    voltage = g("voltage")
    if voltage not in (None, ""):
        item["voltage_raw"] = voltage
    if g("voltage") is not None or g("rule_kind") == "SupplyNets":
        item["supply_net"] = None
        import re

        match = re.search(r"InNet\('([^']+)'\)", str(g("scope1_expression", "")))
        if match:
            item["supply_net"] = match.group(1)
    return item


def collect_net_classes(board: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for nc in getattr(board, "net_classes", []) or []:
        out.append(
            {
                "name": getattr(nc, "name", None),
                "kind": getattr(getattr(nc, "kind", None), "name", None)
                or str(getattr(nc, "kind", None)),
                "enabled": bool(getattr(nc, "enabled", True)),
                "member_count": getattr(nc, "member_count", None),
                "members": list(getattr(nc, "members", []) or []),
            }
        )
    return out


# --------------------------------------------------------------------------- #
# schematic classes (Blanket + Parameter Set) and differential-pair directives
# --------------------------------------------------------------------------- #

def _coord_mils(loc: Any) -> tuple[float, float] | None:
    """Convert a schematic location to mils.

    Altium stores coordinates as ``integer * 10 mil`` plus a fractional part
    scaled by 1/10000 (the ``.X``/``.Y`` fields are in 10-mil units with the
    fraction stored separately). Some objects (net labels, wires) expose a plain
    ``(x, y)`` tuple in 10-mil units instead, which we also accept.
    """
    if loc is None:
        return None
    if isinstance(loc, (tuple, list)) and len(loc) >= 2:
        try:
            return (float(loc[0]) * 10.0, float(loc[1]) * 10.0)
        except (TypeError, ValueError):
            return None
    x = getattr(loc, "x", None)
    y = getattr(loc, "y", None)
    xf = getattr(loc, "x_frac", 0) or 0
    yf = getattr(loc, "y_frac", 0) or 0
    if x is None or y is None:
        return None
    return (float(x) * 10.0 + float(xf) / 10000.0, float(y) * 10.0 + float(yf) / 10000.0)


def _point_mils(point: Any) -> tuple[float, float] | None:
    x = getattr(point, "x_mils", None)
    y = getattr(point, "y_mils", None)
    if x is None or y is None:
        return None
    return (float(x), float(y))


def _polygon_bbox(points: list[tuple[float, float]]) -> tuple[float, float, float, float] | None:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _point_in_bbox(point: tuple[float, float], bbox: tuple[float, float, float, float]) -> bool:
    x, y = point
    return bbox[0] <= x <= bbox[2] and bbox[1] <= y <= bbox[3]


def _blanket_points(blanket: Any) -> list[tuple[float, float]]:
    points = []
    for vertex in getattr(blanket, "vertices", None) or []:
        xy = _coord_mils(vertex)
        if xy:
            points.append(xy)
    return points


def build_symbol_designator_map(design: Any) -> dict[str, dict[str, Any]]:
    """Map a schematic symbol UUID -> its physical designator and unit.

    A multi-part component (e.g. a dual-diode ``VD3``) is drawn as several
    symbols that share one physical designator; ``to_json()`` collapses them and
    keeps only one. The compiled schematic graph keeps every occurrence, so we
    read it here to recover the symbol -> designator/unit mapping.
    """
    out: dict[str, dict[str, Any]] = {}
    top = design.to_json()

    for occ in (top.get("compiled_schematic_graph") or {}).get("component_occurrences") or []:
        identity = occ.get("source_identity") or {}
        uuid = identity.get("sch.source_key.source_uuid")
        if not uuid:
            continue
        out[str(uuid)] = {
            "designator": occ.get("physical_designator") or occ.get("source_designator"),
            "display_designator": occ.get("display_designator"),
            "unit": occ.get("unit"),
            "body_style": occ.get("body_style"),
        }

    # Fall back to the simpler compiled index for anything not covered above.
    fallback = (top.get("indexes") or {}).get("svg_to_component") or {}
    for uuid, designator in fallback.items():
        if uuid and designator and uuid not in out:
            out[str(uuid)] = {
                "designator": designator,
                "display_designator": None,
                "unit": None,
                "body_style": None,
            }
    return out


def collect_schematic_classes(design: Any) -> dict[str, Any]:
    """Extract schematic component classes and differential-pair directives.

    In Altium, component/net classes on a schematic are authored as a
    *Parameter Set* (a directive) placed either on a *Blanket* region (which
    applies to everything the blanket covers) or directly on a wire/net. This
    reads the raw objects because altium_monkey's compiled JSON drops them.
    """
    symbol_map = build_symbol_designator_map(design)

    component_classes: list[dict[str, Any]] = []
    net_classes: list[dict[str, Any]] = []
    differential_pair_directives: list[dict[str, Any]] = []

    for doc in getattr(design, "schdocs", []) or []:
        sheet = getattr(doc, "filepath", None)
        sheet_name = getattr(sheet, "name", None) or (str(sheet) if sheet else None)

        # Component objects with their placement, keyed by unique id.
        placed: list[dict[str, Any]] = []
        try:
            for comp in getattr(doc, "components", []) or []:
                uid = getattr(comp, "unique_id", None)
                xy = _coord_mils(getattr(comp, "location", None))
                if uid and xy:
                    info = symbol_map.get(uid) or {}
                    placed.append(
                        {
                            "unique_id": uid,
                            "designator": info.get("designator") or uid,
                            "unit": info.get("unit"),
                            "display_designator": info.get("display_designator"),
                            "part_count": getattr(comp, "part_count", None),
                            "point": xy,
                        }
                    )
        except Exception:
            placed = []

        blankets = []
        try:
            for blanket in getattr(doc, "blankets", []) or []:
                points = _blanket_points(blanket)
                blankets.append(
                    {
                        "unique_id": getattr(blanket, "unique_id", None),
                        "points": points,
                        "bbox": _polygon_bbox(points),
                    }
                )
        except Exception:
            blankets = []

        try:
            parameter_sets = list(getattr(doc, "parameter_sets", []) or [])
        except Exception:
            parameter_sets = []

        for ps in parameter_sets:
            params = {
                str(getattr(p, "name", "")): str(getattr(p, "text", ""))
                for p in (getattr(ps, "parameters", []) or [])
            }
            loc = _coord_mils(getattr(ps, "location", None))

            if "CompClassName" in params:
                members: list[str] = []
                # Prefer the blanket that contains the directive's location.
                bbox = None
                for blanket in blankets:
                    if loc and blanket["bbox"] and _point_in_bbox(loc, blanket["bbox"]):
                        bbox = blanket["bbox"]
                        break
                if bbox is None:
                    # Fall back to the nearest blanket (directive sits on its edge).
                    best = None
                    for blanket in blankets:
                        if not blanket["bbox"]:
                            continue
                        bb = blanket["bbox"]
                        cx = (bb[0] + bb[2]) / 2.0
                        cy = (bb[1] + bb[3]) / 2.0
                        if loc:
                            dist = (loc[0] - cx) ** 2 + (loc[1] - cy) ** 2
                            if best is None or dist < best[0]:
                                best = (dist, bb)
                    if best:
                        bbox = best[1]
                unmapped = 0
                if bbox is not None:
                    for item in placed:
                        if not _point_in_bbox(item["point"], bbox):
                            continue
                        designator = item["designator"]
                        # ``placed`` only holds symbols with a compiled designator
                        # mapping; entries without one are stray/unplaced symbols.
                        if designator and designator != item["unique_id"]:
                            members.append(str(designator))
                        else:
                            unmapped += 1
                component_classes.append(
                    {
                        "name": params["CompClassName"],
                        "parameters": params,
                        "sheet": sheet_name,
                        "member_count": len(set(members)),
                        "members": sorted(set(members)),
                        "unmapped_symbols": unmapped,
                        "location_mm": [
                            None if loc is None else round(loc[0] * 0.0254, 4),
                            None if loc is None else round(loc[1] * 0.0254, 4),
                        ],
                    }
                )
                continue

            if params.get("DifferentialPair", "").lower() in ("true", "1", "yes"):
                # A differential-pair directive spans exactly the pair's two
                # nets. Pick the net labels that sit at comparable distance from
                # the directive (the nearest cluster), which avoids grabbing
                # unrelated labels that happen to be a little further away.
                attached: list[str] = []
                try:
                    labels = list(doc.get_net_labels())
                except Exception:
                    labels = []
                candidates: list[tuple[float, str]] = []
                for label in labels:
                    lxy = _coord_mils(getattr(label, "location", None))
                    text = getattr(label, "text", None)
                    if not (loc and lxy and text):
                        continue
                    dist = ((lxy[0] - loc[0]) ** 2 + (lxy[1] - loc[1]) ** 2) ** 0.5
                    candidates.append((dist, str(text)))
                if candidates:
                    nearest = min(d for d, _ in candidates)
                    cutoff = nearest * 1.25
                    attached = [text for dist, text in sorted(candidates) if dist <= cutoff]
                differential_pair_directives.append(
                    {
                        "class_name": params.get("DifferentialPairClassName"),
                        "attached_nets": sorted(set(attached)),
                        "parameters": params,
                        "sheet": sheet_name,
                    }
                )
                continue

            net_classes.append(
                {
                    "name": params.get("NetClassName") or params.get("Rule") or ps.name,
                    "parameters": params,
                    "sheet": sheet_name,
                }
            )

    # Collapse repeated diff-pair directives on the same class into one entry.
    merged: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
    for item in differential_pair_directives:
        key = (str(item.get("class_name")), tuple(item.get("attached_nets") or []))
        if key in merged:
            merged[key]["directive_count"] += 1
            continue
        merged[key] = dict(item)
        merged[key]["directive_count"] = 1
    differential_pair_directives = list(merged.values())

    return {
        "component_classes": component_classes,
        "net_classes": net_classes,
        "differential_pair_directives": differential_pair_directives,
    }
