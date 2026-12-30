"""Opt-in example for the exploration quest acceptance checks."""

QUEST_DEFINITIONS = {
    "river-survey": {
        "version": "v1",
        "title": "河谷勘察",
        "description": "沿河谷寻找可以安全渡河的浅滩。",
        "location_id": "camp",
        "minimum_level": 1,
        "objectives": {"survey": {"location_id": "river", "required": 2}},
        "reward_copper": 15,
    },
}
