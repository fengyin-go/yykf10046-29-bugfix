"""纠错反馈领域服务：凭复核确认凭据离线办结，确认纠错后自动创建标注样本并触发重训计数器。

离线约定：独立纠错台凭人工复核发放的「确认凭据」受理纠错，可在离线状态下办结；
复联后提交时由本服务核验——
1. 凭据必须对应一张已确认、且持有复核回执的人工复核单（确认阶段可追溯）；
2. 纠错单绑定的预测登记号必须与该复核单实际关联的预测一致，禁止借用别的回执；
3. 同一张凭据只允许一次有效纠错，断线重试按幂等返回原结果，不重复写标注样本；
4. 无需再次选择类别：正确类别直接取复核回执写入的人工最终类别。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class FeedbackService(BaseModuleService):
    MODULE = "feedback"
    ENTITY = "纠错反馈"
    OPERATION_TERM = "确认纠错"
    LIST_FIELDS = [
        "预测编号", "错误说明", "正确类别", "纠正日期",
        "确认凭据", "关联预测登记号", "原复核回执", "受理阶段",
        "登记编号", "负责人", "附注",
    ]
    # 正确类别不再必填：持有效凭据时由复核回执的人工最终类别自动带入。
    REQUIRED_FIELDS = ["预测编号", "错误说明"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认纠错": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def find_review_by_credential(self, credential: str) -> dict[str, Any] | None:
        token = str(credential or "").strip()
        if not token:
            return None
        return next(
            (row for row in store.rows("review") if row.get("确认凭据") == token),
            None,
        )

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if target == "已确认":
            # 幂等：离线办结后的迟到签收 / 断线重试，返回原纠错，不再写一条、不重复建标注。
            if entry.get("status") == "已确认":
                return entry, f"{self.ENTITY}已{action}（凭据仅一次有效，返回原办结结果）"

            credential = str(entry.get("确认凭据", "")).strip()
            if not credential:
                return None, "缺少确认凭据，离线纠错必须凭人工复核发放的确认凭据办结"

            review = self.find_review_by_credential(credential)
            if review is None:
                entry["受理阶段"] = "凭据无效：查无对应复核单"
                return None, f"确认凭据 {credential} 无对应人工复核单，纠错不能办结"

            # 复核尚未确认（仍处待办）：纠错停在不可办结状态，并留下可追查的确认阶段。
            if review.get("status") != "已确认" or not review.get("复核回执"):
                stage = review.get("凭据阶段") or review.get("status")
                entry["受理阶段"] = f"等待复核确认（复核单当前阶段：{stage}）"
                return None, (
                    f"关联复核单尚处于「{review.get('status')}」确认阶段，"
                    "未取得复核回执，纠错不能办结"
                )

            linked_pred_no = review.get("关联预测登记号")
            if str(entry.get("预测编号", "")).strip() != str(linked_pred_no or "").strip():
                entry["受理阶段"] = "凭据与预测登记号不一致，禁止借用其他回执"
                return None, (
                    f"确认凭据指向预测 {linked_pred_no}，与纠错单登记的 "
                    f"{entry.get('预测编号')} 不一致，禁止借用其他复核回执"
                )

            # 同一张凭据全局只允许一次有效纠错。
            duplicate = next(
                (row for row in store.rows(self.MODULE)
                 if row["id"] != entry_id
                 and row.get("确认凭据") == credential
                 and row.get("status") == "已确认"),
                None,
            )
            if duplicate is not None:
                return None, (
                    f"确认凭据 {credential} 已用于纠错 {duplicate['id']}，"
                    "一张凭据只允许一次有效纠错"
                )

            # 无需再次选择类别：实际写入的人工最终类别以复核回执为准。
            final_category = review.get("最终类别", "")
            entry["正确类别"] = final_category
            entry["关联预测登记号"] = linked_pred_no
            entry["原复核回执"] = review.get("复核回执")
            entry["受理阶段"] = "凭据已生效，离线纠错已办结"

            # 纠错确认→自动创建标注样本（跨模块写入随同一事务落库）。
            prediction = next(
                (row for row in store.rows("prediction")
                 if row.get("登记编号") == linked_pred_no),
                None,
            )
            annotation_rows = store.rows("annotation")
            new_id = max((int(r.get("id", 0)) for r in annotation_rows), default=0) + 1
            annotation_rows.append({
                "id": new_id,
                "案例编号": (prediction or {}).get("案例编号", entry.get("预测编号", "")),
                "标注类别": final_category,
                "标注人员": "纠错自动标注",
                "标注日期": entry.get("纠正日期", ""),
                "status": "已确认",
                "pending": False, "abnormal": False,
            })

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"
