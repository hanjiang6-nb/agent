"""真实授权群原文缩小分页重放；不制造飞书消息或模型成功响应。"""

from uuid import uuid4
from sqlalchemy import select
from app.db.session import SessionLocal
from app.models.conversation import ConversationObservation, ConversationState
from app.models.feishu import FeishuMessage
from app.models.run import Run
from app.models.topic import ConversationTopic
from app.repositories.conversations import advance_association, current_associations
from app.services.conversation_context import capture_conversation
from app.services.conversation_window import (
    adopt_published_history,
    record_observations,
    select_window,
    source_query,
)
from app.services.project_board import BoardProblem
from tests.attention_fixture import AttentionFixture
from tests.conversation_fixture import ConversationFixture, row_data


class WindowCoverageTests(AttentionFixture):
    def test_legacy_adoption_only_acknowledges_matching_visible_versions(self):
        with self.factory.begin() as session:
            state = session.scalar(
                select(ConversationState).where(ConversationState.scope == self.scope)
            )
            history = session.get(Run, state.published_run_id).input_data
            original = next(m for m in history["messages"] if not m["deleted"])
            row = session.get(
                FeishuMessage, (self.settings.app_id, original["message_id"])
            )
            row.last_observation_id = "changed-since-publish-" + uuid4().hex
            session.flush()
            adopt_published_history(session, state, self.settings.app_id, history)
            seen = {
                r.message_id for r in session.scalars(select(ConversationObservation))
            }
            self.assertNotIn(row.message_id, seen)
            self.assertGreater(len(seen), 0)
            _, page, _ = select_window(
                session,
                state,
                self.settings.app_id,
                history,
                [],
                set(),
                full_limit=2,
                page_size=24,
            )
            self.assertIn(row.message_id, page["changed_message_ids"])
            self.assertFalse(seen.intersection(page["changed_message_ids"]))

    def test_reviews_advance_individually_then_idle(self):
        with self.factory.begin() as session:
            state = session.scalar(
                select(ConversationState).where(ConversationState.scope == self.scope)
            )
            topics = list(
                session.scalars(
                    select(ConversationTopic)
                    .where(
                        ConversationTopic.scope == self.scope,
                        ConversationTopic.chat_id == state.chat_id,
                        ConversationTopic.active.is_(True),
                    )
                    .limit(2)
                )
            )
            self.assertEqual(len(topics), 2)
            all_rows = session.scalars(
                source_query(self.scope, state.chat_id, self.settings.app_id)
            )
            record_observations(
                session,
                self.scope,
                state.chat_id,
                {m.message_id: m.last_observation_id for m in all_rows},
            )
            todo = {str(t.id) for t in topics}
            history = {}
            for remaining in (2, 1):
                rows, page, _ = select_window(
                    session,
                    state,
                    self.settings.app_id,
                    history,
                    topics,
                    todo,
                    full_limit=2,
                    page_size=2,
                )
                (selected,) = page["feedback_topic_ids"]
                self.assertIn(selected, todo)
                self.assertEqual(page["has_more"], remaining > 1)
                topic = next(t for t in topics if str(t.id) == selected)
                self.assertTrue(
                    {c["message_id"] for c in topic.payload["contributions"]}
                    <= rows.keys()
                )
                todo.remove(selected)
                history = {"window": page}
            _, idle, _ = select_window(
                session,
                state,
                self.settings.app_id,
                history,
                topics,
                todo,
                full_limit=2,
                page_size=2,
            )
            self.assertFalse(idle["pending"])

    def test_burst_and_archived_withdrawal_use_source_versions(self):
        with self.factory.begin() as session:
            state = session.scalar(
                select(ConversationState).where(ConversationState.scope == self.scope)
            )
            state.published_run_id = state.active_run_id = None
            visible = session.scalars(
                source_query(self.scope, state.chat_id, self.settings.app_id)
            ).all()
            self.assertGreater(len(visible), 6, "需要足够的真实授权群原文测试多页")
            expected = {m.message_id: m.last_observation_id for m in visible}
            batches = []
            history = {}
            while len(batches) <= len(expected):
                rows, page, _ = select_window(
                    session,
                    state,
                    self.settings.app_id,
                    history,
                    [],
                    set(),
                    full_limit=3,
                    page_size=3,
                )
                if not page["pending"]:
                    break
                ids = set(page["changed_message_ids"])
                self.assertLessEqual(len(ids), 3)
                self.assertFalse(any(ids & seen for seen in batches))
                batches.append(ids)
                record_observations(
                    session, self.scope, state.chat_id, page["observations"]
                )
                history = {"window": page}
            self.assertEqual(set.union(*batches), set(expected))
            rows = session.scalars(
                select(ConversationObservation).where(
                    ConversationObservation.scope == self.scope
                )
            ).all()
            self.assertEqual({r.message_id: r.observation for r in rows}, expected)
            old = next(m for m in visible if m.message_id in batches[0])
            # 对已离开当前页的真实原文注入数据库撤回边界；不触碰群内消息。
            old.deleted = True
            old.last_observation_id = "withdraw-test-" + uuid4().hex
            session.flush()
            rows, updated, _ = select_window(
                session,
                state,
                self.settings.app_id,
                history,
                [],
                set(),
                full_limit=3,
                page_size=3,
            )
            self.assertEqual(updated["changed_message_ids"], [old.message_id])
            self.assertTrue(rows[old.message_id].deleted)


class WindowPublicationTests(ConversationFixture):
    business_sample = True

    def test_new_arrival_during_real_completed_page_advances_to_next_page(self):
        with self.factory.begin() as session:
            state = session.get(ConversationState, (self.scope, self.chat))
            state.published_run_id = state.active_run_id = None
            context = capture_conversation(
                session, state, self.settings, full_limit=2, page_size=24
            )
            run = session.get(Run, self.run_data["id"])
            self.assertEqual(context["messages"], run.input_data["messages"])
            self.assertEqual(context["tasks"], run.input_data["tasks"])
            self.assertEqual(run.status, "succeeded")
            # 原始输入及完整输出是真实千问历史；只补此次重放的分页元数据和摘要。
            run.input_data = {
                **run.input_data,
                "window": context["window"],
                "source_hash": context["source_hash"],
            }
            state.active_run_id = run.id
            state.attempted_hash = context["source_hash"]
            with SessionLocal() as live:
                extra = live.scalar(
                    source_query(self.scope, self.chat, self.settings.app_id)
                    .where(
                        FeishuMessage.message_id.not_in(
                            context["window"]["context_ids"]
                        ),
                        FeishuMessage.sender_type == "user",
                    )
                    .order_by(FeishuMessage.create_time_ms.desc())
                )
                self.assertIsNotNone(extra, "真实群必须有原模型执行之后的新增消息")
                session.add(FeishuMessage(**row_data(extra)))
                extra_id = extra.message_id
            session.flush()
            advance_association(
                session, state, self.settings, full_limit=2, page_size=24
            )
            self.assertEqual(state.published_run_id, run.id)
            next_run = session.get(Run, state.active_run_id)
            self.assertEqual(
                next_run.input_data["window"]["changed_message_ids"], [extra_id]
            )
            self.assertEqual(next_run.status, "pending")
            with self.assertRaises(BoardProblem):
                current_associations(session, self.scope, self.chat, self.settings)
