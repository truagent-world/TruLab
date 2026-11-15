"""Synthetic demo_school collaboration; no school-specific runtime tools."""
SCENARIO = {
    "groups": ["teachers"],
    "agents": [
        {"name": "alice", "role": "整理课程名单", "groups": ["teachers"]},
        {"name": "bob", "role": "核对课程人数", "groups": ["teachers"]},
    ],
    "channels": [{"name": "enrollment", "members": ["alice", "bob"]}],
    "tasks": [{"channel": "teachers", "title": "整理数学课名单",
               "instruction": "读取组共享目录的 students.csv，将数学课学生名单写入 math.md；核对后显式完成任务。"}],
}
