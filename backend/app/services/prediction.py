"""预测结果领域服务：低置信度自动标记需要人工复核，关联模型版本和分类树。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class PredictionService(BaseModuleService):
    MODULE = "prediction"
    ENTITY = "预测结果"
    OPERATION_TERM = "确认预测"
    LIST_FIELDS = [
        "案例编号", "预测类别", "置信度", "模型版本",
        "模型原类别", "最终类别", "复核回执", "关联复核单",
        "登记编号", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["案例编号", "预测类别", "置信度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认预测": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _check_confidence_threshold(self, confidence: float) -> bool:
        """检查置信度是否低于阈值，低于阈值需要人工复核。"""
        rules = store.rows("confidence")
        for rule in rules:
            if rule.get("status") == "已确认":
                threshold = float(rule.get("最低阈值", 50))
                if confidence < threshold:
                    return True
        return False

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if target == "已确认":
            conf = float(entry.get("置信度", 100))
            if self._check_confidence_threshold(conf):
                entry["abnormal"] = True
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        return entry, f"{self.ENTITY}已{action}"
