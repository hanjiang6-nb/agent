"""以实际已发布职责验证通知账本，事务始终回滚，不在测试中发送消息。"""

import os
from unittest import skipUnless
from copy import deepcopy
from unittest import TestCase
from sqlalchemy import select
from app.db.session import SessionLocal
from app.models.sync_operation import SyncOperation
from app.models.responsibility import Responsibility
from app.repositories.project_analyses import config_scope
from app.services.bot_dispatch import queue_role_notices, validate_role_notice
from app.services.project_board import BoardProblem


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class RoleNoticeTests(TestCase):
    def setUp(self):
        self.settings, self.scope = config_scope()
        self.session = SessionLocal()

    def tearDown(self):
        self.session.rollback()
        self.session.close()

    def planned(self):
        for _ in range(3):
            queue_role_notices(self.session, self.scope, self.settings)
        self.session.flush()
        rows = self.session.scalars(
            select(SyncOperation).where(
                SyncOperation.scope == self.scope,
                SyncOperation.key.like("role-dispatch:%"),
            )
        ).all()
        self.assertEqual(len(rows), 1, "真实测试职责只产生一个通知意图")
        return {
            c.name: deepcopy(getattr(rows[0], c.name))
            for c in rows[0].__table__.columns
        }

    def test_real_duty_produces_one_scoped_notification(self):
        op = self.planned()
        self.assertEqual(op["payload"]["bot_dispatch"]["kind"], "responsibility")
        self.assertIn("测试", op["payload"]["text"])
        self.assertNotIn("publication_task_id", op["payload"])
        row = self.session.get(Responsibility, op["payload"]["responsibility_id"])
        if op["payload"]["role_revision"] != row.revision:
            # 已送达历史保留发送当时的版本，不把后来模型重整伪装为再次发送。
            self.assertEqual(op["state"], "succeeded")
            self.assertTrue(op["message_id"])
            with self.assertRaises(BoardProblem):
                validate_role_notice(self.session, op, self.settings)
        current_plan = deepcopy(op)
        current_plan["payload"]["role_revision"] = row.revision
        validate_role_notice(self.session, current_plan, self.settings)

    def test_other_chat_or_old_revision_cannot_send(self):
        original = self.planned()
        op = deepcopy(original)
        op["chat_id"] = "outside_authorized_chat"
        with self.assertRaises(BoardProblem):
            validate_role_notice(self.session, op, self.settings)
        op = deepcopy(original)
        row = self.session.get(Responsibility, op["payload"]["responsibility_id"])
        op["payload"]["role_revision"] = row.revision + 1
        with self.assertRaises(BoardProblem):
            validate_role_notice(self.session, op, self.settings)
