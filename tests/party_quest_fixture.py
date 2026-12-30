"""Opt-in group quest content for isolated service tests."""

PARTY_QUEST_DEFINITIONS = {
    "river-survey-party": {
        "version": "v1",
        "title": "河谷协作勘察",
        "description": "队伍共同探索河谷两次。",
        "task_item_id": "field-notes",
        "objectives": {"survey": {"location_id": "river", "required": 2}},
        "reward_copper": 15,
    },
}
