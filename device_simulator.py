from dataclasses import dataclass


ACTIONS = {"ALERT_MOTION_ON": True, "ALERT_MOTION_OFF": False}
RESULT_LABELS = {"applied": "指令已执行", "offline": "设备离线", "unknown_action": "设备无法识别指令"}


@dataclass(frozen=True)
class CameraState:
    online: bool
    alert_enabled: bool


def execute(camera, action):
    if action not in ACTIONS:
        return camera, "unknown_action"
    if not camera.online:
        return camera, "offline"
    return CameraState(True, ACTIONS[action]), "applied"


def grade_device_test(config, expected_action, action):
    before = CameraState(config["online"], config["alert_before"])
    after, result = execute(before, action)
    expected_result = "applied" if before.online else "offline"
    passed = action == expected_action and after.alert_enabled == config["alert_after"] and result == expected_result
    return {
        "device_pass": passed, "device_result": result, "device_alert_after": after.alert_enabled,
    }
