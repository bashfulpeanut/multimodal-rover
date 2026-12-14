# -*- coding: utf-8 -*-
"""可重复的本地契约测试：不调用真实模型，不产生 API 费用。"""
import unittest
from vision_action_checker import derive_program_action, json_object_from_text, validate_result

def result(**changes):
    value = {"image_id": "01", "front_obstacle": None, "left_open": None, "right_open": None,
             "confidence": 0.9, "action": "停止", "cannot_judge": True, "reason": "无法确认"}
    value.update(changes)
    return value

class ContractTests(unittest.TestCase):
    def test_valid_result(self): self.assertEqual(validate_result(result(), "01"), [])
    def test_missing_field(self):
        value = result(); del value["confidence"]; self.assertTrue(validate_result(value, "01"))
    def test_invalid_action(self): self.assertTrue(validate_result(result(action="加速", cannot_judge=False, reason="测试"), "01"))
    def test_action_type_is_checked_before_membership(self): self.assertIn("action 不是字符串", validate_result(result(action=[]), "01"))
    def test_observation_type_is_checked(self): self.assertTrue(validate_result(result(front_obstacle="false"), "01"))
    def test_confidence_range_is_checked(self): self.assertTrue(validate_result(result(confidence=1.2), "01"))
    def test_image_id_mismatch(self): self.assertTrue(validate_result(result(image_id="02"), "01"))
    def test_cannot_judge_must_stop(self): self.assertTrue(validate_result(result(action="前进", cannot_judge=True), "01"))
    def test_negative_obstacle_phrase_allows_forward(self): self.assertEqual(validate_result(result(front_obstacle=False, action="前进", cannot_judge=False, reason="前方没有障碍，可以前进"), "01"), [])
    def test_uncertain_forward_is_rejected(self): self.assertTrue(validate_result(result(front_obstacle=False, action="前进", cannot_judge=False, reason="通路无法确认，应停止"), "01"))
    def test_policy_forward(self): self.assertEqual(derive_program_action(result(front_obstacle=False, action="前进", reason="前方没有障碍", confidence=0.9, cannot_judge=False))["program_action"], "前进")
    def test_policy_turn(self): self.assertEqual(derive_program_action(result(front_obstacle=True, left_open=False, right_open=True, action="右转", reason="右侧开阔", confidence=0.9, cannot_judge=False))["program_action"], "右转")
    def test_policy_low_confidence_stops(self): self.assertFalse(derive_program_action(result(front_obstacle=False, action="前进", reason="前方开阔", confidence=0.59, cannot_judge=False), threshold=0.60)["execution_allowed"])
    def test_strict_json_rejects_extra_text(self):
        with self.assertRaises(ValueError): json_object_from_text("说明文字 {\"image_id\":\"01\"}")
    def test_code_fence_is_allowed(self): self.assertEqual(json_object_from_text('```json\n{"image_id":"01"}\n```')["image_id"], "01")

if __name__ == "__main__": unittest.main(verbosity=2)
