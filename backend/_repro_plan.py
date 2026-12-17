# 复现脚本：模拟 coa_agent._generate 的算子调用链（assess_situation 回灌 → generate_defense_plan）
import httpx
from app.c2.knowledge import get_scenario, get_knowledge

BASE = "http://localhost:8005/api/v1/operators"

target = {
    "uuid": "T-17",
    "type": "boat",
    "iff": "unknown",
    "rcs": 1.0,
    "track": [
        {"t": 0, "longitude": 121.62, "latitude": 31.10, "altitude": 0, "speed": 8.0},
        {"t": 30, "longitude": 121.62, "latitude": 31.13, "altitude": 0, "speed": 8.0},
        {"t": 60, "longitude": 121.62, "latitude": 31.16, "altitude": 0, "speed": 8.0},
    ],
}
scenario = get_scenario()
knowledge = get_knowledge()

with httpx.Client(timeout=15) as c:
    # ① assess_situation 回灌（同 _generate 步骤 3）
    sit = c.post(f"{BASE}/assess_situation", json={"targets": [target], "scenario": scenario})
    print("assess_situation:", sit.status_code)
    if sit.status_code != 200:
        print(sit.text[:800])
        raise SystemExit(1)
    summaries = sit.json().get("targetSummaries") or []
    intent_results = {s["uuid"]: s["intent"] for s in summaries if s.get("uuid") and s.get("intent")}
    threat_results = {s["uuid"]: s["threat"] for s in summaries if s.get("uuid") and s.get("threat")}
    print("回灌键:", list(intent_results), list(threat_results))

    # ② generate_defense_plan（同 _generate 步骤 3 逐组调用）
    payload = {
        "targets": [target],
        "scenario": scenario,
        "knowledge": knowledge,
        "intentResults": intent_results,
        "threatResults": threat_results,
    }
    r = c.post(f"{BASE}/generate_defense_plan", json=payload)
    print("generate_defense_plan:", r.status_code)
    print(r.text[:1200])
