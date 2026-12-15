#!/usr/bin/env python3
"""Sinh dashboard Grafana `day28-overview.json` (>= 12 panel). Chạy: python3 scripts/gen-dashboard.py"""
import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "prometheus"}
panels = []
_id = [0]


def panel(kind, title, targets, x, y, w, h, unit=None, desc="", thresholds=None, extra=None):
    _id[0] += 1
    p = {
        "id": _id[0], "type": kind, "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [{"datasource": DS, "refId": chr(65 + i), "expr": e, "legendFormat": lg, "instant": kind in ("stat", "gauge", "table")}
                    for i, (e, lg) in enumerate(targets)],
        "fieldConfig": {"defaults": {"unit": unit or "short", "thresholds": thresholds or {"mode": "absolute", "steps": [{"color": "green", "value": None}]}}, "overrides": []},
        "options": {},
    }
    if kind == "timeseries":
        p["options"] = {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}}
    if kind == "stat":
        p["options"] = {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}, "colorMode": "value", "graphMode": "area"}
    if extra:
        p.update(extra)
    panels.append(p)


red_below = lambda v: {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": v}]}
red_above = lambda v: {"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "red", "value": v}]}

# Hàng 1: sức khỏe tổng thể
panel("stat", "Target up / tổng", [('sum(up)', "up"), ('count(up)', "total")], 0, 0, 4, 4, desc="Cần 10/10 target", thresholds=red_below(10))
panel("stat", "Cảnh báo đang bắn", [('count(ALERTS{alertstate="firing"}) or vector(0)', "firing")], 4, 0, 4, 4, thresholds=red_above(1))
panel("stat", "Availability chat 1h", [('day28:availability_1h', "availability")], 8, 0, 4, 4, unit="percentunit", desc="SLO >= 99%", thresholds=red_below(0.99))
panel("stat", "Chi phí LLM (USD)", [('sum(litellm_spend_metric_total) or vector(0)', "spend")], 12, 0, 4, 4, unit="currencyUSD", desc="Tổng chi tiêu LiteLLM")
panel("stat", "Phiên bản Gold", [('day28_pipeline_gold_version', "gold_version")], 16, 0, 4, 4, desc="Phiên bản Gold đã công bố")
panel("stat", "Độ trễ CDC (s)", [('day28_pipeline_cdc_delay_seconds', "cdc")], 20, 0, 4, 4, unit="s", thresholds=red_above(120))

# Hàng 2
panel("timeseries", "Target up/down theo job", [('up', "{{job}}")], 0, 4, 12, 7, desc="1 = up, 0 = down")
panel("timeseries", "Độ tươi Gold: giây kể từ lần công bố", [('day28_pipeline_published_seconds', "published_seconds")], 12, 4, 12, 7, unit="s",
      desc="Chỉ để quan sát. Gold chỉ đổi khi nguồn đổi nên KHÔNG dùng làm alert.")

# Hàng 3
panel("timeseries", "Độ trễ p95: agent vs LiteLLM", [('day28:latency_p95_5m', "agent chat p95"), ('day28:litellm_latency_p95_5m', "litellm p95")], 0, 11, 12, 7, unit="s")
panel("timeseries", "Lượt chat theo kết quả (/phút)", [('sum by (outcome) (rate(day28_agent_chats_total[1m])) * 60', "{{outcome}}")], 12, 11, 12, 7, unit="short")

# Hàng 4
panel("timeseries", "Token vào / ra (/phút)", [('sum(rate(litellm_input_tokens_metric_total[5m])) * 60', "input"), ('sum(rate(litellm_output_tokens_metric_total[5m])) * 60', "output")], 0, 18, 12, 7)
panel("timeseries", "Gọi công cụ MCP theo tên (/phút)", [('sum by (tool) (rate(day28_mcp_tool_calls_total{outcome="ok"}[5m])) * 60', "{{tool}}")], 12, 18, 12, 7)

# Hàng 5
panel("timeseries", "Công cụ bị từ chối theo vai trò (1h)", [('sum by (tool, role) (increase(day28_agent_tool_denied_total[1h]))', "agent {{tool}}/{{role}}"),
                                                         ('sum by (tool, role) (increase(day28_mcp_tool_denied_total[1h]))', "mcp {{tool}}/{{role}}")], 0, 25, 12, 7)
panel("timeseries", "Bước pipeline theo kết quả (/10 phút)", [('sum by (step, outcome) (increase(day28_pipeline_steps_total[10m]))', "{{step}}/{{outcome}}")], 12, 25, 12, 7)

# Hàng 6
panel("timeseries", "Sandbox: lần chạy theo kết quả (1h)", [('sum by (outcome) (increase(day28_sandbox_runs_total[1h]))', "{{outcome}}")], 0, 32, 8, 7)
panel("timeseries", "A2A: tác vụ theo kết quả (1h)", [('sum by (outcome) (increase(day28_a2a_tasks_total[1h]))', "{{outcome}}")], 8, 32, 8, 7)
panel("timeseries", "Qdrant: số yêu cầu REST (/phút)", [('sum by (endpoint) (rate(rest_responses_total[5m])) * 60 or vector(0)', "{{endpoint}}")], 16, 32, 8, 7)

dash = {
    "uid": "day28-overview", "title": "Day28 · Tổng quan trợ lý dữ liệu", "tags": ["day28"], "timezone": "browser",
    "schemaVersion": 39, "version": 1, "refresh": "10s", "time": {"from": "now-1h", "to": "now"},
    "panels": panels, "templating": {"list": []}, "annotations": {"list": []},
}
out = Path(__file__).resolve().parent.parent / "config/grafana/provisioning/dashboards-json/day28-overview.json"
out.write_text(json.dumps(dash, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print(f"wrote {out} ({len(panels)} panels)")
