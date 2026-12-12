import copy
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

import pytest

from app.engines.sld import (
    ALLOWED_CONNECTIONS,
    NODE_TYPES,
    PORTS,
    LayoutOptions,
    SldDiagram,
    autolayout,
    check_connection,
    check_operation,
    diagram_json_schema,
    diff_versions,
    topology_changes,
    types_may_connect,
    validate,
)


# ------------------------------------------------------------------ synthetic topology (shape of the simulator's network)
def make_substation(ss="SS01", n_feeders=5, dts_per_feeder=4, base_dt=1):
    N, E = [], []
    sec_of = {1: "A", 2: "A", 3: "B", 4: "B", 5: "C"}
    N.append(dict(asset_id=f"GRID-{ss}", asset_type="grid_source", name=f"{ss} 33 kV incomer", voltage_kv=33.0, substation_id=ss))
    N.append(dict(asset_id=f"BUS-{ss}-33", asset_type="busbar", name="33 kV bus", voltage_kv=33.0, substation_id=ss, parent_asset_id=f"GRID-{ss}"))
    for i, sec in enumerate("ABC", 1):
        N.append(dict(asset_id=f"PTR-{ss}-{i}", asset_type="power_transformer", name=f"PTR {i}", rated_kva=10000, substation_id=ss, parent_asset_id=f"BUS-{ss}-33",
                      attrs={"hv_kv": 33.0, "lv_kv": 11.0}))
        N.append(dict(asset_id=f"BUS-{ss}-{sec}", asset_type="busbar", name=f"11 kV bus {sec}", voltage_kv=11.0, substation_id=ss, parent_asset_id=f"PTR-{ss}-{i}"))
    N.append(dict(asset_id=f"CAP-{ss}-1", asset_type="capacitor_bank", name="Cap bank", voltage_kv=11.0, rated_kva=1200, substation_id=ss, parent_asset_id=f"BUS-{ss}-A"))
    dt_no = base_dt
    for f in range(1, n_feeders + 1):
        fid = f"FDR-{ss}-{f:02d}"
        N.append(dict(asset_id=f"CB-{ss}-{f:02d}", asset_type="circuit_breaker", name=f"CB {f}", voltage_kv=11.0, rated_a=630, state="closed", substation_id=ss,
                      parent_asset_id=f"BUS-{ss}-{sec_of[f]}", feeder_id=fid))
        N.append(dict(asset_id=f"ISO-{ss}-{f:02d}", asset_type="isolator", name=f"ISO {f}", voltage_kv=11.0, rated_a=630, state="closed", substation_id=ss,
                      parent_asset_id=f"CB-{ss}-{f:02d}", feeder_id=fid))
        N.append(dict(asset_id=fid, asset_type="feeder", name=f"Feeder {f}", voltage_kv=11.0, rated_a=300, substation_id=ss, parent_asset_id=f"ISO-{ss}-{f:02d}", feeder_id=fid))
        sw = f"SW-{fid}-01"
        N.append(dict(asset_id=sw, asset_type="switch", name=f"Sectionaliser {f}", voltage_kv=11.0, state="closed", substation_id=ss, parent_asset_id=fid, feeder_id=fid))
        for k in range(dts_per_feeder):
            did = f"DT-{dt_no:04d}"
            dt_no += 1
            parent = fid if k < dts_per_feeder // 2 else sw
            N.append(dict(asset_id=did, asset_type="distribution_transformer", name=did, rated_kva=315, substation_id=ss, parent_asset_id=parent, feeder_id=fid,
                          attrs={"hv_kv": 11.0, "lv_kv": 0.433}))
            for c in range(3):
                N.append(dict(asset_id=f"CON-{did}-{c}", asset_type="consumer", name="c", substation_id=ss, feeder_id=fid, dt_id=did, connected_load_kw=25.0))
    return N


def rects_overlap(a, b, pad=0.0):
    ax0, ay0, ax1, ay1 = a.position.x, a.position.y, a.position.x + a.width, a.position.y + a.height
    bx0, by0, bx1, by1 = b.position.x, b.position.y, b.position.x + b.width, b.position.y + b.height
    return ax0 < bx1 - pad and bx0 < ax1 - pad and ay0 < by1 - pad and by0 < ay1 - pad


TIE_EDGES = [dict(**{"from": "FDR-SS01-01", "to": "SW-TIE-001"}, connection_type="tie", normally_open=True),
             dict(**{"from": "SW-TIE-001", "to": "FDR-SS01-03"}, connection_type="tie", normally_open=True)]


def full_ss():
    nodes = make_substation()
    nodes.append(dict(asset_id="SW-TIE-001", asset_type="switch", name="Tie 1", voltage_kv=11.0, state="open", substation_id="SS01", attrs={"is_tie": True}))
    nodes.append(dict(asset_id="SOL-01", asset_type="solar_pv", name="Rooftop PV", rated_kw=50, substation_id="SS01", parent_asset_id="DT-0002", feeder_id="FDR-SS01-01"))
    return nodes


# ------------------------------------------------------------------ matrix & schema
def test_connection_matrix_is_symmetric_complete_plain_dict():
    assert isinstance(ALLOWED_CONNECTIONS, dict)
    assert set(ALLOWED_CONNECTIONS) == set(NODE_TYPES) == set(PORTS)
    for a, lst in ALLOWED_CONNECTIONS.items():
        for b in lst:
            assert a in ALLOWED_CONNECTIONS[b], (a, b)
    assert types_may_connect("busbar", "power_transformer") and types_may_connect("power_transformer", "busbar")
    assert not types_may_connect("load", "load")
    assert not types_may_connect("grid_source", "load")
    assert not types_may_connect("distribution_transformer", "distribution_transformer")
    assert not types_may_connect("power_transformer", "distribution_transformer")
    assert not types_may_connect("generator", "load")
    json.dumps(ALLOWED_CONNECTIONS)


def test_schema_roundtrip_react_flow_names_and_extras():
    d = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"})
    j = d.to_json()
    assert j["schema_version"] == "1.0"
    e = j["edges"][0]
    assert "sourceHandle" in e and "targetHandle" in e and "source" in e and "target" in e
    n = j["nodes"][0]
    assert set(["id", "type", "position", "data"]) <= set(n)
    d2 = SldDiagram.from_json(json.loads(json.dumps(j)))
    assert d2.to_json() == j
    # UI-added extras are preserved
    j["nodes"][0]["selected"] = True
    j["nodes"][0]["data"]["custom_note"] = "x"
    d3 = SldDiagram.from_json(j)
    assert d3.to_json()["nodes"][0]["selected"] is True and d3.to_json()["nodes"][0]["data"]["custom_note"] == "x"
    s = diagram_json_schema()
    assert s["x-ports"]["power_transformer"]["hv"]["max"] == 1 and set(s["x-node-types"]) == set(NODE_TYPES)


# ------------------------------------------------------------------ autolayout
def test_autolayout_substation_is_valid_with_expected_structure():
    d = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"})
    rep = d.meta["validation"]
    assert rep["valid"], [i for i in rep["issues"] if i["severity"] == "error"]
    types = {}
    for n in d.nodes:
        types[n.type] = types.get(n.type, 0) + 1
    assert types["grid_source"] == 1 and types["power_transformer"] == 3
    assert types["circuit_breaker"] == 5 and types["isolator"] == 5 and types["feeder"] == 5
    assert types["distribution_transformer"] == 20 and types["load"] == 20 and types["solar_pv"] == 1 and types["capacitor_bank"] == 1
    assert types["switch"] == 6  # 5 sectionalisers + 1 tie
    assert types["busbar"] >= 4  # 33 kV + 3 sections (+ junction / LV busbars)
    tie_edges = [e for e in d.edges if e.data.connection_type == "tie"]
    assert len(tie_edges) == 2 and all(e.data.normally_open for e in tie_edges)
    assert d.node_map()["SW-TIE-001"].data.state == "open"
    assert d.meta["frames"][0]["id"] == "SS01"
    # voltages were inferred for everything
    assert all((n.data.voltage_kv or n.data.hv_kv) for n in d.nodes if n.type != "meter")
    # a fan-out from a one-terminal device produced junction busbars, not rule violations
    assert any(getattr(n.data, "junction", False) for n in d.nodes)


def test_autolayout_geometry_no_overlap_rows_and_grid_snap():
    d = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"}, LayoutOptions(grid=20))
    nm = d.node_map()
    for n in d.nodes:
        assert n.position.x % 20 == 0 and n.position.y % 20 == 0
    ns = d.nodes
    for i in range(len(ns)):
        for j in range(i + 1, len(ns)):
            assert not rects_overlap(ns[i], ns[j]), (ns[i].id, ns[j].id)
    # every non-tie parent -> child edge points downwards
    for e in d.edges:
        if e.data.normally_open:
            continue
        s, t = nm[e.source], nm[e.target]
        assert t.position.y > s.position.y, (e.source, e.target)
    # 11 kV bus sections span their children
    for sec in "ABC":
        bus = nm[f"BUS-SS01-{sec}"]
        kids = [nm[e.target] for e in d.edges if e.source == bus.id]
        assert kids
        assert bus.position.x <= min(k.position.x for k in kids) + 1
        assert bus.position.x + bus.width >= max(k.position.x + k.width for k in kids) - 1


def test_autolayout_is_deterministic():
    a = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"}).to_json()
    b = autolayout(list(reversed(full_ss())), TIE_EDGES, {"type": "substation", "id": "SS01"}).to_json()
    for j in (a, b):
        j["meta"].pop("generated_at")
    assert a == b


def test_autolayout_feeder_scope_includes_upstream_and_tie_stub():
    d = autolayout(full_ss(), TIE_EDGES, {"type": "feeder", "id": "FDR-SS01-01"})
    ids = {n.id for n in d.nodes}
    assert {"GRID-SS01", "BUS-SS01-33", "PTR-SS01-1", "BUS-SS01-A", "CB-SS01-01", "ISO-SS01-01", "FDR-SS01-01", "SW-TIE-001"} <= ids
    assert "FDR-SS01-02" not in ids and "PTR-SS01-2" not in ids
    stub = d.node_map()["FDR-SS01-03"]
    assert stub.data.stub is True
    assert d.meta["validation"]["valid"], d.meta["validation"]["issues"]
    assert len(d.nodes) < len(autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"}).nodes)


def test_autolayout_network_scope_two_substations_side_by_side():
    nodes = make_substation("SS01", 2, 2, 1) + make_substation("SS02", 2, 2, 100)
    d = autolayout(nodes, None, {"type": "network"})
    assert d.meta["validation"]["valid"], [i for i in d.meta["validation"]["issues"] if i["severity"] == "error"]
    assert {f["id"] for f in d.meta["frames"]} == {"SS01", "SS02"}
    f1, f2 = sorted(d.meta["frames"], key=lambda f: f["x"])
    assert f1["x"] + f1["width"] <= f2["x"]


def test_autolayout_options_and_truncation():
    d = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"}, LayoutOptions(include_dts=False))
    assert not any(n.type in ("distribution_transformer", "load") for n in d.nodes)
    d2 = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"}, LayoutOptions(max_dts_per_feeder=2))
    assert sum(n.type == "distribution_transformer" for n in d2.nodes) == 10
    assert d2.meta["truncated_dts"]
    d3 = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"}, LayoutOptions(include_loads=False))
    assert not any(n.type == "load" for n in d3.nodes) and d3.meta["validation"]["valid"]


# ------------------------------------------------------------------ rule engine
def D(nodes, edges):
    return {"id": "t", "name": "t", "nodes": nodes, "edges": edges}


def N(id, type, **data):
    data.setdefault("label", id)
    data.setdefault("asset_id", id)
    return {"id": id, "type": type, "position": {"x": 0, "y": 0}, "data": data}


def E(id, s, t, sh=None, th=None, **data):
    return {"id": id, "source": s, "target": t, "sourceHandle": sh, "targetHandle": th, "data": data}


def small_ok():
    return D([N("G", "grid_source", voltage_kv=33), N("B33", "busbar", voltage_kv=33), N("T", "power_transformer", hv_kv=33, lv_kv=11),
              N("B11", "busbar", voltage_kv=11), N("CB", "circuit_breaker", voltage_kv=11, state="closed"), N("F", "feeder", voltage_kv=11),
              N("DT", "distribution_transformer", hv_kv=11, lv_kv=0.433), N("L", "load", voltage_kv=0.433)],
             [E("e1", "G", "B33", "out", "top"), E("e2", "B33", "T", "bottom", "hv"), E("e3", "T", "B11", "lv", "top"), E("e4", "B11", "CB", "bottom", "a"),
              E("e5", "CB", "F", "b", "in"), E("e6", "F", "DT", "out", "hv"), E("e7", "DT", "L", "lv", "conn")])


def rules(rep):
    return {i.rule for i in rep.issues}


def test_validate_clean_diagram():
    rep = validate(small_ok())
    assert rep.valid and not rep.errors(), rep.to_dict()
    assert rep.stats["sources"] == 1 and rep.stats["components"] == 1


def test_validate_connection_matrix_and_voltage_rules():
    d = small_ok()
    d["nodes"].append(N("L2", "load", voltage_kv=0.433))
    d["edges"].append(E("x", "L", "L2", "conn", "conn"))
    rep = validate(d)
    assert "CONN_NOT_ALLOWED" in rules(rep) and not rep.valid
    d = small_ok()
    d["nodes"].append(N("F2", "feeder", voltage_kv=33.0))
    d["edges"].append(E("x", "CB", "F2", "b", "in"))  # CB side already used; also 11 kV vs 33 kV
    rep = validate(d)
    assert {"VOLTAGE_MISMATCH", "PORT_OVERLOAD"} <= rules(rep)
    v = next(i for i in rep.issues if i.rule == "VOLTAGE_MISMATCH")
    assert "transformer" in v.message and "11" in v.message and "33" in v.message


def test_validate_transformer_rules():
    d = small_ok()
    d["nodes"].append(N("B11b", "busbar", voltage_kv=11))
    d["edges"].append(E("x", "T", "B11b", "lv", "top"))  # second LV connection
    rep = validate(d)
    assert "TRAFO_LV_CONNECTION" in rules(rep)
    d = small_ok()
    d["edges"] = [e for e in d["edges"] if e["id"] != "e3"]  # LV winding unconnected
    assert "TRAFO_LV_CONNECTION" in rules(validate(d))
    d = small_ok()
    d["nodes"][2]["data"].update(hv_kv=11, lv_kv=33)
    assert "TRAFO_VOLTAGE_ORDER" in rules(validate(d))
    d = small_ok()
    d["nodes"][2]["data"].pop("lv_kv")
    assert "TRAFO_VOLTAGE_MISSING" in rules(validate(d))
    # meters are measurement taps: allowed on a winding without breaking 'exactly one'
    d = small_ok()
    d["nodes"].append(N("M", "meter", voltage_kv=0.433))
    d["edges"].append(E("x", "DT", "M", "lv", "conn"))
    rep = validate(d)
    assert rep.valid, rep.to_dict()


def test_validate_integrity_rules():
    d = small_ok()
    d["nodes"].append(N("L", "load"))
    assert "DUP_NODE_ID" in rules(validate(d))
    d = small_ok()
    d["nodes"][7]["data"]["asset_id"] = "F"
    assert "DUP_ASSET_ID" in rules(validate(d))
    d = small_ok()
    d["edges"].append(E("e1", "G", "B33", "out", "top"))
    assert "DUP_EDGE_ID" in rules(validate(d))
    d = small_ok()
    d["edges"].append(E("zz", "G", "NOPE", "out", "top"))
    assert "EDGE_DANGLING" in rules(validate(d))
    d = small_ok()
    d["edges"].append(E("zz", "F", "F", "out", "in"))
    assert "SELF_LOOP" in rules(validate(d))
    d = small_ok()
    d["edges"].append(E("dup", "B33", "T", "bottom", "hv"))
    assert "DUP_EDGE" in rules(validate(d))
    d = small_ok()
    d["edges"][0]["sourceHandle"] = "left"
    assert "UNKNOWN_HANDLE" in rules(validate(d))


def test_validate_orphans_sources_and_incomplete_paths():
    d = small_ok()
    d["nodes"].append(N("X", "capacitor_bank", voltage_kv=11))
    assert "ORPHAN_NODE" in rules(validate(d))
    d = small_ok()
    d["nodes"] = [n for n in d["nodes"] if n["id"] != "G"]
    d["edges"] = [e for e in d["edges"] if e["source"] != "G"]
    rep = validate(d)
    assert "NO_SOURCE" in rules(rep) and not rep.valid
    # a section that has no path to any source
    d = small_ok()
    d["nodes"] += [N("B2", "busbar", voltage_kv=11), N("F2", "feeder", voltage_kv=11), N("DT2", "distribution_transformer", hv_kv=11, lv_kv=0.433)]
    d["edges"] += [E("a1", "B2", "F2", "bottom", "in"), E("a2", "F2", "DT2", "out", "hv")]
    rep = validate(d)
    ip = [i for i in rep.issues if i.rule == "INCOMPLETE_PATH"]
    assert {n for i in ip for n in i.nodes} >= {"F2", "DT2"} and not rep.valid
    d = D([], [])
    assert validate(d).valid  # empty diagram has nothing wrong


def test_validate_loops_parallel_sources_and_state_rules():
    d = small_ok()
    d["nodes"] += [N("F2", "feeder", voltage_kv=11), N("CB2", "circuit_breaker", voltage_kv=11, state="closed"), N("SWT", "switch", voltage_kv=11, state="closed")]
    d["edges"] += [E("f1", "B11", "CB2", "bottom", "a"), E("f2", "CB2", "F2", "b", "in"), E("f3", "F", "SWT", "out", "a"), E("f4", "SWT", "F2", "b", "out")]
    rep = validate(d)
    assert "FEEDER_LOOP" in rules(rep) and not rep.valid
    # opening the tie removes the loop
    d["nodes"][-1]["data"]["state"] = "open"
    rep = validate(d)
    assert "FEEDER_LOOP" not in rules(rep)
    # two grid sources paralleled through closed devices
    d = small_ok()
    d["nodes"] += [N("G2", "grid_source", voltage_kv=33), N("CBg", "circuit_breaker", voltage_kv=33, state="closed")]
    d["edges"] += [E("g1", "G2", "CBg", "out", "a"), E("g2", "CBg", "B33", "b", "bottom")]
    assert "PARALLEL_SOURCES" in rules(validate(d))
    d["nodes"][-1]["data"]["state"] = "open"
    assert "PARALLEL_SOURCES" not in rules(validate(d))


def test_validate_breaker_isolator_sequencing_and_feeder_protection():
    d = small_ok()
    d["nodes"] += [N("ISO", "isolator", voltage_kv=11, state="closed"), N("F3", "feeder", voltage_kv=11)]
    d["edges"] += [E("h1", "B11", "ISO", "bottom", "a"), E("h2", "ISO", "F3", "b", "in")]
    rep = validate(d)
    assert "ISOLATOR_WITHOUT_BREAKER" in rules(rep)
    d = small_ok()
    d["nodes"] += [N("ISO", "isolator", voltage_kv=11, state="open")]
    d["edges"] = [e for e in d["edges"] if e["id"] != "e5"] + [E("h1", "CB", "ISO", "b", "a"), E("h2", "ISO", "F", "b", "in")]
    rep = validate(d)
    assert "BREAKER_ISOLATOR_STATE" in rules(rep)
    assert "ISOLATOR_WITHOUT_BREAKER" not in rules(rep)
    d = small_ok()
    d["nodes"] += [N("F9", "feeder", voltage_kv=11)]
    d["edges"] += [E("k1", "B11", "F9", "bottom", "in")]
    assert "FEEDER_NO_BREAKER" in rules(validate(d))
    # de-energised section is reported as info only
    d = small_ok()
    d["nodes"][4]["data"]["state"] = "open"
    rep = validate(d)
    dead = [i for i in rep.issues if i.rule == "DEENERGISED"]
    assert dead and dead[0].severity == "info" and {"F", "DT", "L"} <= set(dead[0].nodes) and rep.valid


def test_validate_schema_errors_are_reported_not_raised():
    d = small_ok()
    d["nodes"][0]["type"] = "flux_capacitor"
    rep = validate(d)
    assert not rep.valid and rep.issues[0].rule == "INVALID_SCHEMA"


# ------------------------------------------------------------------ drag-time validation
def test_check_connection_drag_time():
    d = SldDiagram.model_validate(small_ok())
    nm = d.node_map()
    bus11 = nm["B11"]
    ptr = nm["T"]
    # transformer LV to 11 kV bus is fine; handles are suggested
    r = check_connection(ptr, bus11)
    assert r.ok and (r.suggested_source_handle, r.suggested_target_handle) in {("lv", "top"), ("lv", "bottom")}
    # an 11 kV feeder cannot attach to the 33 kV busbar
    f = SldDiagram.model_validate(D([N("B33", "busbar", voltage_kv=33), N("F", "feeder", voltage_kv=11)], [])).node_map()
    r = check_connection(f["B33"], f["F"], "bottom", "in")
    assert not r.ok and r.reasons[0]["rule"] == "VOLTAGE_MISMATCH"
    # without explicit handles the transformer's HV winding is chosen to meet a 33 kV bus
    r = check_connection(f["B33"], ptr)
    assert r.ok and r.suggested_target_handle == "hv"
    # type matrix
    l1 = SldDiagram.model_validate(D([N("L1", "load"), N("L2", "load")], [])).node_map()
    assert check_connection(l1["L1"], l1["L2"]).reasons[0]["rule"] == "CONN_NOT_ALLOWED"
    assert not check_connection(l1["L1"], l1["L1"]).ok
    # port capacity: PTR HV already connected in the diagram
    extra = N("B33b", "busbar", voltage_kv=33)
    r = check_connection(extra, nm["T"], "bottom", "hv", diagram=d)
    assert not r.ok and any(x["rule"] == "PORT_OVERLOAD" for x in r.reasons)
    # feeder loop prevention (already connected via the closed path) vs a normally-open tie
    d2 = SldDiagram.model_validate(D(small_ok()["nodes"] + [N("F2", "feeder", voltage_kv=11), N("CB2", "circuit_breaker", voltage_kv=11, state="closed")],
                                     small_ok()["edges"] + [E("f1", "B11", "CB2", "bottom", "a"), E("f2", "CB2", "F2", "b", "in")]))
    n2 = d2.node_map()
    r = check_connection(n2["F"], n2["F2"], "out", "out", diagram=d2)
    assert not r.ok and any(x["rule"] == "FEEDER_LOOP" for x in r.reasons)
    assert check_connection(n2["F"], n2["F2"], "out", "out", diagram=d2, normally_open=True).ok


def test_check_operation_sequencing():
    d = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"})
    r = check_operation(d, "ISO-SS01-01", "open")
    assert not r.ok and r.reasons[0]["rule"] == "ISOLATOR_UNDER_LOAD"
    d_cb = d.model_copy(deep=True)
    d_cb.node_map()["CB-SS01-01"].data.state = "open"
    assert check_operation(d_cb, "ISO-SS01-01", "open").ok
    assert check_operation(d, "CB-SS01-01", "open").ok
    assert check_operation(d, "FDR-SS01-01", "open").reasons[0]["rule"] == "NOT_SWITCHABLE"
    # closing the tie while both feeders are fed from the same source would form a loop
    r = check_operation(d, "SW-TIE-001", "close")
    assert not r.ok and any(x["rule"] == "FEEDER_LOOP" for x in r.reasons)
    # after the faulted feeder's head breaker is open, the tie can restore it
    d_out = d.model_copy(deep=True)
    d_out.node_map()["CB-SS01-03"].data.state = "open"
    assert check_operation(d_out, "SW-TIE-001", "close").ok


# ------------------------------------------------------------------ diff & topology changes
def test_diff_identical_and_layout_only():
    a = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"})
    assert diff_versions(a, a)["summary"]["identical"]
    b = a.model_copy(deep=True)
    b.node_map()["DT-0003"].position.x += 80
    r = diff_versions(a, b)
    assert r["summary"]["nodes_moved"] == 1 and r["summary"]["layout_only"] and not r["summary"]["identical"]
    assert topology_changes(b, a) == []  # moving things is not an electrical change


def test_diff_and_topology_changes_electrical_edits():
    base = autolayout(full_ss(), TIE_EDGES, {"type": "substation", "id": "SS01"})
    new = base.model_copy(deep=True)
    nm = new.node_map()
    nm["DT-0001"].data.rating = 500.0                       # rating change
    nm["DT-0004"].data.hv_kv = 22.0                         # voltage change (risky)
    nm["SW-FDR-SS01-02-01"].data.state = "open"             # operational switch state
    new.nodes.append(base.node_map()["DT-0020"].model_copy(deep=True, update={"id": "DT-NEW", "data": base.node_map()["DT-0020"].data.model_copy(update={"asset_id": "DT-NEW", "label": "DT-NEW"})}))
    new.edges.append(base.edges[0].model_copy(deep=True, update={"id": "e:new", "source": "FDR-SS01-05", "target": "DT-NEW", "sourceHandle": "out", "targetHandle": "hv"}))
    removed = next(e for e in new.edges if e.target == "DT-0010")
    new.edges = [e for e in new.edges if e.id != removed.id]  # disconnect DT-0010
    dv = diff_versions(base, new)
    s = dv["summary"]
    assert s["nodes_added"] == 1 and s["edges_added"] == 1 and s["edges_removed"] == 1 and s["nodes_changed"] == 3 and not s["layout_only"]
    ch = {c["id"]: c for c in dv["nodes"]["changed"]}
    assert ch["DT-0001"]["changes"]["rating"] == {"before": 315.0, "after": 500.0} and ch["DT-0001"]["electrical"]
    assert ch["SW-FDR-SS01-02-01"]["changes"]["state"] == {"before": "closed", "after": "open"}
    tc = topology_changes(new, base)
    ops = {(t["op"], t.get("asset_id") or t.get("to_asset_id")) for t in tc}
    assert ("add_asset", "DT-NEW") in ops and ("connect", "DT-NEW") in ops
    assert ("disconnect", "DT-0010") in ops or ("disconnect", "FDR-SS01-03") in ops or any(t["op"] == "disconnect" for t in tc)
    assert ("switch_state", "SW-FDR-SS01-02-01") in ops
    mod = {t["asset_id"]: t for t in tc if t["op"] == "modify_asset"}
    assert mod["DT-0001"]["risk"] == "low" and mod["DT-0004"]["risk"] == "high"
    assert all(t["requires_approval"] for t in tc)
    con = next(t for t in tc if t["op"] == "connect")
    assert con["implied_by_asset_change"] is True
    # reverse direction yields the inverse edits
    inv = topology_changes(base, new)
    assert any(t["op"] == "remove_asset" and t["asset_id"] == "DT-NEW" for t in inv)
