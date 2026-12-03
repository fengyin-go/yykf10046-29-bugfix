"""人工复核领域服务：复核确认后最终类别回写关联预测，纠错触发标注更新。

关联约定：复核单的「预测编号」填写预测结果的预测登记号（prediction.登记编号，
如 AI-0061），同一案例下不同模型版本的预测凭登记号分别核对，不再按案例编号
模糊匹配。确认时生成确认凭据/复核回执，预测结果凭回执保存人工最终类别，
模型原类别（预测类别）保持不变。
"""
from __future__ import annotations

import uuid
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ReviewService(BaseModuleService):
    MODULE = "review"
    ENTITY = "人工复核"
    OPERATION_TERM = "确认复核"
    LIST_FIELDS = [
        "预测编号", "复核人员", "复核意见", "最终类别",
        "确认凭据", "凭据阶段", "关联预测登记号", "复核回执",
        "登记编号", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["预测编号", "复核人员", "复核意见"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认复核": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def find_prediction(self, pred_ref: str) -> dict[str, Any] | None:
        """按预测登记号查找关联预测；纯数字时兼容按预测记录 id 查找。

        绝不按案例编号匹配——同一案例的不同模型版本会产生多条预测，
        案例编号无法确定复核单指向哪一条预测身份。
        """
        ref = str(pred_ref or "").strip()
        if not ref:
            return None
        for row in store.rows("prediction"):
            if str(row.get("登记编号", "")).strip() == ref:
                return row
        if ref.isdigit():
            return store.find("prediction", int(ref))
        return None

    @staticmethod
    def issue_credential(entry_id: int) -> str:
        return f"RCP-{entry_id:04d}-{uuid.uuid4().hex[:8]}"

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        # 提交确认即发放确认凭据：离线纠错台可先领凭据，待复核办结后再离线办结纠错。
        if target == "待确认":
            if not entry.get("确认凭据"):
                entry["确认凭据"] = self.issue_credential(entry_id)
            entry["凭据阶段"] = "待确认"

        if target == "已确认":
            # 幂等：确认回包丢失后重试，直接返回原复核回执，不重复回写、不换凭据。
            if entry.get("status") == "已确认" and entry.get("复核回执"):
                return entry, f"{self.ENTITY}已{action}（凭据已生效，返回原回执）"

            final_category = str(entry.get("最终类别", "")).strip()
            if not final_category:
                return None, "复核缺少最终类别，无法生成已复核结果回执"

            pred = self.find_prediction(str(entry.get("预测编号", "")))
            if pred is None:
                return None, (
                    f"未找到预测登记号 {entry.get('预测编号')} 关联的预测，"
                    "请核对预测登记号而非案例编号"
                )

            credential = entry.get("确认凭据") or self.issue_credential(entry_id)
            receipt = f"RCP-{entry_id:04d}-{uuid.uuid4().hex[:8]}"

            entry["确认凭据"] = credential
            entry["关联预测登记号"] = pred.get("登记编号")
            entry["复核回执"] = receipt
            entry["凭据阶段"] = "已确认"

            # 回写真正关联的那一条预测：模型原类别保留，另存人工最终类别与回执。
            pred["最终类别"] = final_category
            pred["模型原类别"] = pred.get("预测类别")
            pred["复核回执"] = receipt
            pred["关联复核单"] = entry_id
            pred["status"] = "已确认"
            pred["pending"] = False

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"
