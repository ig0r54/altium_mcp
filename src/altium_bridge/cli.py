"""Offline CLI bridge between Codex and Altium files (via altium_monkey).

Step 1 scope: read-only commands. Every command prints a single JSON document
to stdout so an LLM/tool can consume it without parsing prose. Errors are
reported as JSON with ``ok: false`` and a non-zero exit code.

Commands:
    probe       Load a project/board and report a summary (sanity check).
    netlist     Schematic netlist: nets, pins, values.
    read-sch    Schematic components + BOM.
    read-pcb    PCB components, pads, tracks, vias, regions, nets.
    classes     PCB net/component/pad classes.
    rules       PCB design rules in mm (clearance, width, via, supply nets...).
    notes       Free-text notes and labels from the schematic sheets.
    check       Design checks (nominals, voltage, rails, domains, pinout).
    assert      Evaluate user assertion files against the design.
    check-clearance  Flag copper-to-copper clearance violations.
    edit-pcb    Apply a JSON route spec (tracks/vias/regions) and save.
    render      Render schematic or PCB to SVG (for visual inspection).
    pinout      Import SOM/SoC pin definitions to JSON.
    diff        Semantic netlist diff between two projects/boards.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import analysis as analysis_mod
from . import asserts as asserts_mod
from . import drc as drc_mod
from . import enrich as enrich_mod
from . import netchecks as netchecks_mod
from . import netmeta as netmeta_mod
from . import serialize as ser
from . import textnet as textnet_mod
from .config import ConfigError, load_config
from .pinout import PinoutError, load_pinout, save_pinout
from .units import MIL_PER_MM, mils_to_mm


def _emit(payload: dict[str, Any], ok: bool = True) -> None:
    payload = {"ok": ok, **payload}
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def _fail(message: str, **extra: Any) -> int:
    _emit({"error": message, **extra}, ok=False)
    return 1


def _load_design(prj: Path, variant: str | None = None):
    from altium_monkey import AltiumDesign

    design = AltiumDesign.from_prjpcb(str(prj))
    if variant:
        _apply_variant(design, variant)
    return design


def _load_design_metadata(prj: Path):
    from altium_monkey import AltiumDesign
    from altium_monkey.altium_design import AltiumProjectLoadMode

    return AltiumDesign.from_prjpcb(str(prj), load_mode=AltiumProjectLoadMode.METADATA_ONLY)


def _apply_variant(design: Any, variant: str | None) -> None:
    if not variant:
        return
    available = list(design.get_variants() or [])
    if variant not in available:
        matches = [name for name in available if name.lower() == variant.lower()]
        if len(matches) != 1:
            raise ValueError(
                f"variant {variant!r} not found; available: {', '.join(available) or 'none'}"
            )
        variant = matches[0]
    design.project.set_current_variant(variant)


def cmd_variants(args: argparse.Namespace) -> int:
    design = _load_design_metadata(Path(args.prj))
    project = getattr(design, "project", None)
    variants = dict(getattr(project, "variants", {}) or {}) if project else {}
    current = project.get_current_variant() if project else None
    items = []
    for name, data in variants.items():
        dnp = sorted(str(x) for x in (data.get("DNP") or []) if str(x))
        items.append(
            {
                "name": name,
                "is_current": name == current,
                "dnp_count": len(dnp),
                "dnp": dnp,
                "variation_count": int(data.get("variation_count") or 0),
                "parameter_count": int(data.get("parameter_count") or 0),
            }
        )
    _emit({"source": str(args.prj), "current_variant": current, "variants": items})
    return 0


def _load_pcb(args: argparse.Namespace):
    from altium_monkey import AltiumPcbDoc

    if args.pcb:
        return AltiumPcbDoc.from_file(str(Path(args.pcb))), str(args.pcb)
    design = _load_design(Path(args.prj))
    paths = design.get_pcbdoc_paths()
    if not paths:
        raise FileNotFoundError("No PcbDoc referenced by project")
    board = design.load_pcbdoc(paths[0])
    return board, str(paths[0])


def cmd_probe(args: argparse.Namespace) -> int:
    design = _load_design(Path(args.prj), getattr(args, "variant", None))
    payload = design.to_json()
    summary = {
        "project": str(args.prj),
        "schema": payload.get("schema"),
        "sheets": payload.get("sheets"),
        "component_count": len(payload.get("components") or []),
        "pcbdoc_paths": [str(p) for p in design.get_pcbdoc_paths()],
        "current_variant": (payload.get("project") or {}).get("current_variant"),
        "variants": payload.get("variants") or [],
    }
    _emit(summary)
    return 0


def _load_sch_meta(design: Any) -> dict[str, Any]:
    try:
        return enrich_mod.collect_schematic_meta(design)
    except Exception:
        return {"power_ports": {}, "net_labels": {}, "notes": [], "texts": []}


def _supply_rules(design: Any) -> dict[str, dict[str, Any]]:
    try:
        paths = design.get_pcbdoc_paths()
        if not paths:
            return {}
        board = design.load_pcbdoc(paths[0])
        return enrich_mod.collect_supply_rules(board)
    except Exception:
        return {}


def build_netlist(
    design: Any,
    *,
    net: str | None = None,
    designator: str | None = None,
    no_enrich: bool = False,
    with_voltages: bool = False,
    with_domains: bool = False,
    config: Any = None,
    pinout: Any = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build the netlist payload + component list for one loaded design.

    Shared by ``cmd_netlist`` and ``cmd_diff`` so both see identical data.
    """
    raw = design.to_netlist().to_json()
    meta = _load_sch_meta(design)
    supply = _supply_rules(design)
    components = design.to_json().get("components") or []

    net_meta: dict[str, Any] = {}
    if with_voltages or with_domains:
        net_meta = netmeta_mod.build_net_metadata(
            design, config, pinout, netlist=raw, components=components
        )

    nets: list[dict[str, Any]] = []
    for entry in raw.get("nets") or []:
        if not no_enrich:
            entry = enrich_mod.annotate_net(entry, meta, supply)
        serialized = ser.serialize_net_dict(entry)
        info = net_meta.get(str(serialized.get("name")))
        if info is not None:
            serialized = netmeta_mod.annotate_net_dict(serialized, info)
        nets.append(serialized)

    query = (net or "").strip().lower()
    if query:
        nets = [n for n in nets if query in str(n.get("name", "")).lower()]
    if designator:
        des = designator.strip().lower()
        nets = [
            n
            for n in nets
            if any(d.lower() == des for d in n.get("pins_by_designator", {}))
        ]

    payload: dict[str, Any] = {
        "source": str(getattr(design, "prjpcb_path", "") or ""),
        "net_count": len(nets),
        "nets": nets,
    }
    sheets = [
        {"filename": s}
        for s in sorted({sh for n in nets for sh in (n.get("sheets") or [])})
    ]
    payload["sheets"] = sheets
    payload["cross_sheet_nets"] = [
        {"name": n["name"], "sheets": n["sheets"]}
        for n in nets
        if n.get("is_cross_sheet")
    ]
    if not no_enrich:
        payload["power_rails"] = sorted(
            str(n["name"]) for n in nets if n.get("is_power_rail")
        )
        payload["ground_nets"] = sorted(
            str(n["name"]) for n in nets if n.get("is_ground")
        )
    if net_meta:
        payload["rail_map"] = [
            info.to_dict()
            for info in sorted(net_meta.values(), key=lambda m: m.name)
            if info.is_power_rail and not info.is_ground
        ]
    return payload, components


def cmd_netlist(args: argparse.Namespace) -> int:
    design = _load_design(Path(args.prj), getattr(args, "variant", None))
    config = load_config(getattr(args, "config", None))
    pinout_path = getattr(args, "pinout", None) or config.pinout_path()
    pinout = load_pinout(pinout_path) if pinout_path else None
    payload, components = build_netlist(
        design,
        net=args.net,
        designator=args.designator,
        no_enrich=args.no_enrich,
        with_voltages=getattr(args, "with_voltages", False),
        with_domains=getattr(args, "with_domains", False),
        config=config,
        pinout=pinout,
    )
    payload["source"] = str(args.prj)

    fmt = (getattr(args, "format", None) or "json").lower()
    if fmt == "text":
        text = textnet_mod.render_text(
            payload,
            components=None if args.no_components else components,
            title=str(args.prj),
        )
        sys.stdout.write(text)
        return 0
    _emit(payload)
    return 0


def _pin_net_map(design: Any) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for net in design.to_netlist().to_json().get("nets") or []:
        for term in net.get("terminals") or []:
            des, pin = term.get("designator"), term.get("pin")
            if des is not None and pin is not None:
                out[(str(des), str(pin))] = net.get("name")
    return out


def _schematic_pins(design: Any) -> dict[str, list[dict[str, Any]]]:
    pin_net = _pin_net_map(design)
    symbol_unit = {
        uuid: info.get("unit")
        for uuid, info in enrich_mod.build_symbol_designator_map(design).items()
    }
    by_designator: dict[str, list[dict[str, Any]]] = {}
    for doc in getattr(design, "schdocs", []) or []:
        try:
            pins = doc.get_all_pins()
        except Exception:
            continue
        for pin in pins:
            des = str(getattr(pin, "component_designator", ""))
            pin_no = str(getattr(pin, "designator", ""))
            electrical = getattr(pin, "electrical", None)
            uid = getattr(pin, "component_unique_id", None)
            by_designator.setdefault(des, []).append(
                {
                    "pin": pin_no,
                    "name": getattr(pin, "name", None),
                    "electrical": getattr(electrical, "name", None) or str(electrical),
                    "net": pin_net.get((des, pin_no)),
                    "unit": symbol_unit.get(str(uid)) if uid else None,
                }
            )
    return by_designator


def _component_parts(design: Any) -> dict[str, list[dict[str, Any]]]:
    """Map designator -> list of drawn units for multi-part components.

    Only designators drawn with more than one symbol (e.g. a dual diode) are
    returned; single-symbol parts are omitted.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for occ in (design.to_json().get("compiled_schematic_graph") or {}).get(
        "component_occurrences"
    ) or []:
        designator = occ.get("physical_designator") or occ.get("source_designator")
        if not designator:
            continue
        identity = occ.get("source_identity") or {}
        grouped.setdefault(str(designator), []).append(
            {
                "unit": occ.get("unit"),
                "display_designator": occ.get("display_designator"),
                "symbol": identity.get("sch.source_key.source_uuid"),
            }
        )
    return {d: parts for d, parts in grouped.items() if len(parts) > 1}


def cmd_read_sch(args: argparse.Namespace) -> int:
    design = _load_design(Path(args.prj), getattr(args, "variant", None))
    payload = design.to_json()
    components = payload.get("components") or []
    if args.designator:
        des = args.designator.strip().lower()
        components = [c for c in components if str(c.get("designator", "")).lower() == des]

    multi_parts = _component_parts(design)
    for comp in components:
        des = str(comp.get("designator"))
        parts = multi_parts.get(des)
        if parts:
            comp["multi_part"] = True
            comp["units"] = sorted(parts, key=lambda p: (p.get("unit") or 0))
        else:
            comp["multi_part"] = False

    if args.pins:
        pins = _schematic_pins(design)
        for comp in components:
            comp["pins"] = pins.get(str(comp.get("designator")), [])

    _emit(
        {
            "source": str(args.prj),
            "sheet_count": len(payload.get("sheets") or []),
            "component_count": len(components),
            "current_variant": (payload.get("project") or {}).get("current_variant"),
            "variants": payload.get("variants") or [],
            "components": components,
        }
    )
    return 0


def _net_names(board: Any) -> list[str]:
    return [getattr(n, "name", None) for n in board.nets]


def _net_name(names: list[str], index: Any) -> str | None:
    if isinstance(index, int) and 0 <= index < len(names):
        return names[index]
    return None


def cmd_read_pcb(args: argparse.Namespace) -> int:
    board, board_path = _load_pcb(args)
    limit = args.limit
    names = _net_names(board)

    def annotate(item: dict[str, Any], raw: Any) -> dict[str, Any]:
        item["net_name"] = _net_name(names, getattr(raw, "net_index", None))
        return item

    payload = {
        "source": board_path,
        "units": "mm",
        "counts": {
            "components": len(board.components),
            "pads": len(board.pads),
            "tracks": len(board.tracks),
            "vias": len(board.vias),
            "regions": len(board.regions),
            "nets": len(board.nets),
        },
        "components": [ser.serialize_component(c) for c in ser._limit(board.components, limit)],
        "nets": [
            ser.serialize_pcb_net(n, i) for i, n in enumerate(ser._limit(board.nets, limit))
        ],
    }
    if not args.no_geometry:
        payload["tracks"] = [
            annotate(ser.serialize_pcb_track(t), t) for t in ser._limit(board.tracks, limit)
        ]
        def annotate_pad(raw_pad: Any) -> dict[str, Any]:
            item = annotate(ser.serialize_pcb_pad(raw_pad), raw_pad)
            ci = getattr(raw_pad, "component_index", None)
            if isinstance(ci, int) and 0 <= ci < len(board.components):
                item["component"] = getattr(board.components[ci], "designator", None)
            return item

        payload["pads"] = [annotate_pad(p) for p in ser._limit(board.pads, limit)]
        payload["vias"] = [
            annotate(ser.serialize_pcb_via(v), v) for v in ser._limit(board.vias, limit)
        ]
        payload["regions"] = [
            annotate(ser.serialize_pcb_region(r), r)
            for r in ser._limit(board.regions, limit)
        ]
    _emit(payload)
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    design = None
    if args.kind == "pcb":
        board, board_path = _load_pcb(args)
        svg = board.to_svg()
        source = board_path
    else:
        design = _load_design(Path(args.prj))
        if args.sheet:
            svg = design.to_physical_svg(args.sheet)
            source = f"{args.prj}#{args.sheet}"
        else:
            doc = design.schdocs[0]
            svg = doc.to_svg()
            source = str(args.prj)

    out = Path(args.output) if args.output else Path("/tmp/altium-render.svg")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(svg, encoding="utf-8")
    _emit({"source": source, "svg_path": str(out), "svg_bytes": len(svg.encode("utf-8"))})
    return 0


def cmd_check_clearance(args: argparse.Namespace) -> int:
    board, board_path = _load_pcb(args)
    violations, summary = drc_mod.check_clearance(
        board,
        default_gap_mils=args.default_gap * MIL_PER_MM,
        force_gap_mils=None if args.gap is None else args.gap * MIL_PER_MM,
        min_track_width_mils=args.min_width * MIL_PER_MM,
        max_violations=args.max_violations,
    )
    _emit(
        {
            "source": board_path,
            "units": "mm",
            "summary": summary,
            "violations": [v.to_dict() for v in violations],
        }
    )
    return 0


def cmd_edit_pcb(args: argparse.Namespace) -> int:
    import json as _json

    from .router import apply_route

    board, board_path = _load_pcb(args)
    spec = _json.loads(Path(args.route).read_text(encoding="utf-8"))
    report = apply_route(board, spec)
    if not args.no_save:
        board.save(args.output)
    _emit(
        {
            "source": board_path,
            "output": None if args.no_save else str(args.output),
            "units": "mm",
            "report": report.to_dict(),
        },
        ok=not report.errors,
    )
    return 0 if not report.errors else 1


def cmd_classes(args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {"units": "mm"}
    kind_filter = (args.kind or "").strip().lower()

    want_pcb = args.source in ("pcb", "both", "auto")
    want_sch = args.source in ("sch", "both", "auto")
    # "auto" means: include whatever sources the given arguments allow.
    if args.source == "auto":
        want_pcb = bool(args.pcb or args.prj)
        want_sch = bool(args.prj)

    if want_pcb:
        board, board_path = _load_pcb(args)
        pcb_classes = enrich_mod.collect_net_classes(board)
        diff_pairs = []
        for dp in getattr(board, "differential_pairs", []) or []:
            diff_pairs.append(
                {
                    "name": getattr(dp, "name", None),
                    "positive_net": getattr(dp, "positive_net_name", None),
                    "negative_net": getattr(dp, "negative_net_name", None),
                    "layer": getattr(dp, "layer", None),
                }
            )
        if kind_filter:
            wanted = {"diff_pair": "diff_pair", "diffpair": "diff_pair"}.get(
                kind_filter, kind_filter
            )
            pcb_classes = [
                c for c in pcb_classes if str(c.get("kind", "")).lower() == wanted
            ]
        payload["pcb"] = {
            "source": board_path,
            "class_count": len(pcb_classes),
            "classes": pcb_classes,
            "differential_pairs": diff_pairs,
        }

    if want_sch:
        design = _load_design(Path(args.prj) if args.prj else None)
        sch = enrich_mod.collect_schematic_classes(design)
        payload["schematic"] = {
            "source": str(args.prj),
            "component_classes": sch["component_classes"],
            "net_classes": sch["net_classes"],
            "differential_pair_directives": sch["differential_pair_directives"],
        }

    _emit(payload)
    return 0


def cmd_rules(args: argparse.Namespace) -> int:
    board, board_path = _load_pcb(args)
    rules = [enrich_mod.serialize_rule(r) for r in getattr(board, "rules", []) or []]
    if args.kind:
        wanted = args.kind.strip().lower()
        rules = [r for r in rules if str(r.get("kind", "")).lower() == wanted]
    if not args.all:
        rules = [r for r in rules if r.get("enabled")]
    supply = {r["supply_net"]: r for r in rules if r.get("kind") == "SupplyNets"}
    _emit(
        {
            "source": board_path,
            "units": "mm",
            "rule_count": len(rules),
            "supply_nets": sorted(supply.keys()),
            "rules": rules,
        }
    )
    return 0


def cmd_notes(args: argparse.Namespace) -> int:
    design = _load_design(Path(args.prj))
    meta = _load_sch_meta(design)
    if args.raw:
        _emit(
            {
                "source": str(args.prj),
                "notes": meta.get("notes", []),
                "texts": meta.get("texts", []),
            }
        )
        return 0
    _emit(
        {
            "source": str(args.prj),
            "note_count": len(meta.get("notes", [])),
            "notes": [
                {"text": t}
                for t in meta.get("notes", [])
                if not str(t).startswith("=")
            ],
        }
    )
    return 0


def _render_markdown(report: dict[str, Any]) -> str:
    counts = report.get("counts") or {}
    lines = [
        "# Schematic review report",
        "",
        f"Source: {report.get('source', '')}",
        "",
        "| Severity | Count |",
        "|---|---:|",
    ]
    for sev in ("error", "warning", "info"):
        lines.append(f"| {sev} | {counts.get(sev, 0)} |")
    lines.append("")
    findings = report.get("findings") or []
    for sev in ("error", "warning", "info"):
        group = [f for f in findings if ("warning" if f.get("severity") == "warn" else f.get("severity")) == sev]
        if not group:
            continue
        lines.append(f"## {sev.title()} ({len(group)})")
        lines.append("")
        for f in group:
            loc = f.get("designator") or "-"
            rule = (f.get("evidence") or {}).get("rule_id") or f.get("check")
            lines.append(f"- **{rule}** {f.get('check')} {loc}: {f.get('message')}")
        lines.append("")
    return "\n".join(lines)


def cmd_check(args: argparse.Namespace) -> int:
    design = _load_design(Path(args.prj), getattr(args, "variant", None))
    config = load_config(getattr(args, "config", None))
    pinout_path = getattr(args, "pinout", None) or config.pinout_path()
    pinout = load_pinout(pinout_path) if pinout_path else None

    only = None
    if args.only:
        only = [c.strip() for c in args.only.split(",") if c.strip()]

    base_names = set(analysis_mod.CHECKS)
    net_names = set(netchecks_mod.NET_CHECKS)
    if only is None:
        base_selected = sorted(base_names)
        net_selected = [
            name for name in net_names
            if pinout is not None or name not in netchecks_mod._PINOUT_REQUIRED
        ]
    else:
        base_selected = [name for name in only if name in base_names]
        net_selected = [name for name in only if name in net_names]
        unknown = [name for name in only if name not in base_names and name not in net_names]
    report = analysis_mod.run_checks(design, base_selected) if base_selected else {
        "checks": [], "counts": {"error": 0, "warning": 0, "info": 0}, "findings": []
    }
    if only is not None:
        for name in unknown:
            report["findings"].append(
                {"severity": "info", "check": "unknown_check", "designator": None,
                 "message": f"no such check: {name}"}
            )
    if net_selected:
        net_result = netchecks_mod.run_net_checks(design, config, pinout, net_selected)
        report["findings"].extend(f.to_dict() for f in net_result["findings"])
        report["checks"] = list(report.get("checks") or []) + list(net_result["checks"])

    assert_files = list(getattr(args, "asserts", None) or [])
    if assert_files:
        assert_findings = asserts_mod.run_assert_files(design, assert_files)
        report["findings"].extend(assert_findings)
        report["checks"] = list(report["checks"]) + ["assert"]
        report["assert_files"] = assert_files

    order = {"error": 0, "warning": 1, "warn": 1, "info": 2}
    report["findings"].sort(
        key=lambda f: (order.get(f.get("severity"), 3), str(f.get("designator") or ""))
    )
    report["counts"] = _severity_counts(report["findings"])
    report["source"] = str(args.prj)

    if (getattr(args, "format", "json") or "json") == "md":
        sys.stdout.write(_render_markdown(report) + "\n")
    else:
        _emit(report, ok=report["counts"].get("error", 0) == 0)
    return 0 if report["counts"].get("error", 0) == 0 else 1

def _severity_counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"error": 0, "warning": 0, "info": 0}
    for f in findings:
        sev = f.get("severity")
        key = "warning" if sev == "warn" else sev
        if key in counts:
            counts[key] += 1
    return counts


def cmd_assert(args: argparse.Namespace) -> int:
    design = _load_design(Path(args.prj))
    files = list(args.files or [])
    if getattr(args, "stdin", False):
        files.append("-")
    findings: list[dict[str, Any]] = []
    for path in files:
        if path == "-":
            text = sys.stdin.read()
            try:
                rules = asserts_mod.parse_file(text)
                index = asserts_mod.build_index(design)
                for rule in rules:
                    findings.extend(asserts_mod.run_rule(index, rule))
            except asserts_mod.AssertSyntaxError as exc:
                findings.append(
                    {
                        "severity": "error",
                        "check": "assert_syntax",
                        "designator": None,
                        "message": f"<stdin>: {exc}",
                        "evidence": {},
                    }
                )
        else:
            findings.extend(asserts_mod.run_assert_files(design, [path]))

    order = {"error": 0, "warn": 1, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (order.get(f.get("severity"), 3), str(f.get("designator") or "")))
    counts = _severity_counts(findings)
    payload = {
        "source": str(args.prj),
        "files": files,
        "rule_count": len(findings),
        "counts": counts,
        "findings": findings,
    }
    _emit(payload, ok=counts["error"] == 0)
    return 0 if counts["error"] == 0 else 1


def cmd_diff(args: argparse.Namespace) -> int:
    design_a = _load_design(Path(args.prj), getattr(args, "variant", None))
    build, comp_a = build_netlist(
        design_a,
        net=getattr(args, "net", None),
        no_enrich=args.no_enrich,
    )
    build["source"] = str(args.prj)
    payload_a = build
    comps_a = comp_a

    other = args.against or args.baseline
    if not other:
        return _fail("diff needs --against or --baseline <path-to-.PrjPcb>")
    design_b = _load_design(Path(other), getattr(args, "against_variant", None))
    payload_b, comps_b = build_netlist(
        design_b, net=getattr(args, "net", None), no_enrich=args.no_enrich
    )
    payload_b["source"] = str(other)
    label_b = str(other)

    diff = textnet_mod.diff_netlists(
        payload_a, payload_b, comps_a, comps_b
    )

    if (getattr(args, "format", "json") or "json").lower() == "text":
        lines = [
            f"# netlist diff",
            f"# A: {payload_a['source']}",
            f"# B: {label_b}",
            "",
        ]
        if diff["nets_added"]:
            lines.append("nets added: " + " ".join(diff["nets_added"]))
        if diff["nets_removed"]:
            lines.append("nets removed: " + " ".join(diff["nets_removed"]))
        for ch in diff["nets_changed"]:
            lines.append(
                f"~ {ch['net']}: +[{ ' '.join(ch['added_pins']) }] "
                f"-[{ ' '.join(ch['removed_pins']) }]"
            )
        c = diff.get("counts", {})
        if c.get("components_added"):
            lines.append("components added: " + " ".join(diff["components_added"]))
        if c.get("components_removed"):
            lines.append("components removed: " + " ".join(diff["components_removed"]))
        for ch in diff.get("components_value_changed", []):
            lines.append(
                f"~ {ch['designator']}.value: {ch['before']} -> {ch['after']}"
            )
        if textnet_mod.is_empty_diff(diff):
            lines.append("(no differences)")
        sys.stdout.write("\n".join(lines) + "\n")
        return 0

    diff["a"] = payload_a["source"]
    diff["b"] = label_b
    diff["ok"] = True
    json.dump(diff, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


def cmd_pinout(args: argparse.Namespace) -> int:
    action = getattr(args, "action", None)
    if action != "import":
        _emit({"error": f"unsupported pinout action: {action}"}, ok=False)
        return 1
    pinout = load_pinout(args.source)
    save_pinout(pinout, args.output)
    _emit(
        {
            "source": args.source,
            "output": args.output,
            "connectors": {
                name: pinout.pin_count(name) for name in sorted(pinout.connectors)
            },
        }
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="altium-bridge", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("probe", help="Load project and print a summary")
    p.add_argument("prj", help="Path to .PrjPcb")
    p.add_argument("--variant", help="Project variant to apply (default: CurrentVariant)")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("variants", help="List project variants and DNP designators")
    p.add_argument("prj", help="Path to .PrjPcb")
    p.set_defaults(func=cmd_variants)

    p = sub.add_parser("netlist", help="Schematic netlist")
    p.add_argument("prj", help="Path to .PrjPcb")
    p.add_argument("--net", help="Filter nets by substring")
    p.add_argument("--designator", help="Show only nets that touch this designator")
    p.add_argument("--no-enrich", action="store_true", help="Skip power-port/label/supply annotation")
    p.add_argument("--variant", help="Project variant to apply (default: CurrentVariant)")
    p.add_argument("--with-voltages", action="store_true",
                   help="Annotate nets with voltage provenance and source/load hints")
    p.add_argument("--with-domains", action="store_true",
                   help="Annotate nets with IO/power domains (requires pinout/config)")
    p.add_argument("--rail-map", "--config", dest="config", metavar="FILE",
                   help="Review config (JSON/TOML/YAML) with rails and SOM pinout")
    p.add_argument("--pinout", metavar="FILE", help="SOM pin definition (CSV/XLSX/JSON)")
    p.add_argument("--format", choices=["json", "text"], default="json",
                   help="Output: json (default) or compact text netlist")
    p.add_argument("--no-components", action="store_true",
                   help="Omit the component/BOM block in --format text")
    p.set_defaults(func=cmd_netlist)

    p = sub.add_parser("read-sch", help="Schematic components/BOM view")
    p.add_argument("prj", help="Path to .PrjPcb")
    p.add_argument("--designator", help="Filter to a single component")
    p.add_argument("--pins", action="store_true", help="Include pin/electrical/net detail")
    p.add_argument("--variant", help="Project variant to apply (default: CurrentVariant)")
    p.set_defaults(func=cmd_read_sch)

    p = sub.add_parser("read-pcb", help="PCB components/geometry")
    p.add_argument("--prj", help="Path to .PrjPcb")
    p.add_argument("--pcb", help="Path to .PcbDoc (overrides --prj lookup)")
    p.add_argument("--limit", type=int, help="Cap number of items per category")
    p.add_argument("--no-geometry", action="store_true", help="Skip tracks/pads/vias/regions")
    p.set_defaults(func=cmd_read_pcb)

    p = sub.add_parser("classes", help="PCB + schematic classes and differential pairs")
    p.add_argument("--prj", help="Path to .PrjPcb")
    p.add_argument("--pcb", help="Path to .PcbDoc")
    p.add_argument("--kind", help="Filter PCB classes by kind (NET, COMPONENT, PAD, ...)")
    p.add_argument("--source", choices=["auto", "pcb", "sch", "both"], default="auto",
                   help="Which side to report (default: auto)")
    p.set_defaults(func=cmd_classes)

    p = sub.add_parser("rules", help="PCB design rules (mm)")
    p.add_argument("--prj", help="Path to .PrjPcb")
    p.add_argument("--pcb", help="Path to .PcbDoc")
    p.add_argument("--kind", help="Filter by rule kind (Clearance, Width, SupplyNets, ...)")
    p.add_argument("--all", action="store_true", help="Include disabled rules")
    p.set_defaults(func=cmd_rules)

    p = sub.add_parser("notes", help="Schematic free-text notes/labels")
    p.add_argument("prj", help="Path to .PrjPcb")
    p.add_argument("--raw", action="store_true", help="Also dump title-block text strings")
    p.set_defaults(func=cmd_notes)

    p = sub.add_parser("check", help="Design checks: nominals, voltage, rails, domains")
    p.add_argument("prj", help="Path to .PrjPcb")
    p.add_argument("--only", help=(
        "Comma-separated checks (nominals,voltage,unconnected,rail_islands,"
        "voltage_domains,vccio_select,dnp_backfeed,connector_identity,pin_function)"
    ))
    p.add_argument("--rail-map", "--config", dest="config", metavar="FILE",
                   help="Review config (JSON/TOML/YAML) with rails/budget/SOM pinout")
    p.add_argument("--pinout", metavar="FILE",
                   help="SOM pin definition (CSV/XLSX/JSON); overrides config som.pinout")
    p.add_argument("--variant", help="Project variant to apply (default: CurrentVariant)")
    p.add_argument("--format", choices=["json", "md"], default="json",
                   help="Report format (default: json)")
    p.add_argument("--assert", dest="asserts", action="append", metavar="FILE",
                   help="Also evaluate an assertion file (repeatable)")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("check-clearance", help="Flag copper-to-copper clearance violations")
    p.add_argument("--prj", help="Path to .PrjPcb")
    p.add_argument("--pcb", help="Path to .PcbDoc")
    p.add_argument("--gap", type=float, help="Force clearance gap in mm (overrides board rules)")
    p.add_argument("--default-gap", type=float, default=0.2, help="Fallback gap in mm if no rules")
    p.add_argument("--min-width", type=float, default=0.0, help="Ignore tracks thinner than this (mm)")
    p.add_argument("--max-violations", type=int, default=200)
    p.set_defaults(func=cmd_check_clearance)

    p = sub.add_parser("edit-pcb", help="Apply a JSON route spec (tracks/vias/regions)")
    p.add_argument("--prj", help="Path to .PrjPcb")
    p.add_argument("--pcb", help="Path to .PcbDoc (source)")
    p.add_argument("--route", required=True, help="Path to JSON route spec")
    p.add_argument("--output", "-o", required=True, help="Output .PcbDoc path")
    p.add_argument("--no-save", action="store_true", help="Validate spec without writing")
    p.set_defaults(func=cmd_edit_pcb)

    p = sub.add_parser("render", help="Render schematic or PCB to SVG")
    p.add_argument("--kind", choices=["pcb", "sch"], default="pcb")
    p.add_argument("--prj", help="Path to .PrjPcb")
    p.add_argument("--pcb", help="Path to .PcbDoc")
    p.add_argument("--sheet", help="Physical page occurrence ref for schematic render")
    p.add_argument("--output", "-o", help="Output SVG path")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("assert", help="Evaluate assertion files against the design")
    p.add_argument("prj", help="Path to .PrjPcb")
    p.add_argument("files", nargs="*", help="Assertion file(s)")
    p.add_argument("--stdin", action="store_true", help="Also read rules from stdin")
    p.set_defaults(func=cmd_assert)

    p = sub.add_parser("pinout", help="Import SOM/SoC pin definitions to JSON")
    pin_sub = p.add_subparsers(dest="action", required=True)
    imp = pin_sub.add_parser("import", help="Convert CSV/XLSX pin definition to altium-pinout JSON")
    imp.add_argument("source", help="Input .csv/.xlsx/.json pin definition")
    imp.add_argument("--output", "-o", required=True, help="Output JSON path")
    imp.set_defaults(func=cmd_pinout)

    p = sub.add_parser("diff", help="Semantic netlist diff between two projects")
    p.add_argument("prj", help="Path to .PrjPcb (side A)")
    p.add_argument("--against", help="Path to .PrjPcb (side B)")
    p.add_argument("--baseline", help="Path to .PrjPcb baseline (alternative to --against)")
    p.add_argument("--net", help="Restrict diff to nets matching this substring")
    p.add_argument("--no-enrich", action="store_true", help="Skip enrichment")
    p.add_argument("--variant", help="Project variant for side A")
    p.add_argument("--against-variant", help="Project variant for side B")
    p.add_argument("--format", choices=["json", "text"], default="json")
    p.set_defaults(func=cmd_diff)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except FileNotFoundError as exc:
        return _fail(f"File not found: {exc}")
    except Exception as exc:  # noqa: BLE001 - top-level CLI guard
        return _fail(f"{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
