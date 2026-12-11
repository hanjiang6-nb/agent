"""用已完成的千问结果和飞书原始观测，分批重放到独立 PostgreSQL schema。"""

from copy import deepcopy
from uuid import uuid4
from sqlalchemy import select

from app.agent.delegation import duty_snapshot
from app.agent.task_events import normalize_events
from app.db.session import SessionLocal
from app.models.feishu import FeishuMessage
from app.models.responsibility import Responsibility
from app.models.run import Run
from app.models.topic import ConversationTopic, OralTask
from app.repositories.topics import publish_topics, topic_identity
from tests.conversation_fixture import ConversationFixture, row_data
from tests.test_employee_graph import live_sample


class WindowProjectionTests(ConversationFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with SessionLocal() as session:
            runs = session.scalars(select(Run).where(
                Run.kind == "conversation_link", Run.status == "succeeded"
            ).order_by(Run.created_at.desc()))
            sample = next(r for r in runs if r.input_data["scope"] == cls.scope
                          and r.input_data["chat_id"] == cls.chat and not r.input_data.get("window")
                          and r.result.get("employee_graph") and r.result["employee_graph"].get("duties")
                          and sum(t["kind"] == "chitchat" for t in r.result["conversation"]["topics"]) >= 2
                          and any(t.get("task") and t["task"].get("assignee")
                                  for t in r.result["conversation"]["topics"]))
            cls.actual = row_data(sample)
            cls.observed = []
            for m in sample.input_data["messages"]:
                row = row_data(session.get(FeishuMessage, (cls.settings.app_id, m["message_id"])))
                row.update(text=m["text"], deleted=m["deleted"], last_observation_id=m["observation"],
                           create_time_ms=m["create_time_ms"], update_time_ms=m["update_time_ms"])
                cls.observed.append(row)

    def setUp(self):
        super().setUp()
        self.context = deepcopy(self.actual["input_data"])
        self.report = deepcopy(self.actual["result"]["conversation"])
        self.task = next(t for t in self.report["topics"] if t.get("task") and t["task"].get("assignee"))
        self.topic_id = topic_identity(self.context, self.task)
        with self.factory.begin() as session:
            for observed in self.observed:
                session.merge(FeishuMessage(**deepcopy(observed)))
            self.publish(session, self.context, self.report, self.actual["result"]["employee_graph"])

    def publish(self, session, context, report, graph=None):
        data = deepcopy(self.actual)
        data.update(id=uuid4(), input_data=deepcopy(context), result={"conversation": deepcopy(report)})
        if graph is not None:
            data["result"]["employee_graph"] = deepcopy(graph)
        run = Run(**data)
        session.add(run)
        session.flush()
        publish_topics(session, run)
        session.flush()
        return run.id

    def window(self, changed, visible):
        return {**self.context, "window": {"changed_message_ids": list(changed)},
                "messages": [m for m in self.context["messages"] if m["message_id"] in visible]}

    def oral(self, session):
        return session.scalar(select(OralTask).where(OralTask.topic_id == self.topic_id))

    def test_background_replay_preserves_task_and_duty_versions(self):
        chat = next(t for t in self.report["topics"] if t["kind"] == "chitchat")
        changed = {chat["anchor"]["message_id"]}
        context = self.window(changed, changed | {self.task["anchor"]["message_id"]})
        with self.factory.begin() as session:
            oral = self.oral(session)
            previous = (oral.current_run_id, oral.version, oral.chat_source_hash, oral.sync_state)
            duties = {d.id: (d.revision, d.run_id) for d in session.scalars(select(Responsibility).where(Responsibility.active))}
            self.assertTrue(duties)
            for _ in range(2):
                self.publish(session, context, {"topics": [chat], "bindings": []},
                             {"duties": [], "assignments": []})
                self.assertTrue(oral.active)
                self.assertEqual(previous, (oral.current_run_id, oral.version, oral.chat_source_hash, oral.sync_state))
                self.assertEqual(duties, {d.id: (d.revision, d.run_id) for d in session.scalars(
                    select(Responsibility).where(Responsibility.active))})

    def test_partial_progress_preserves_assignment_and_original_observations(self):
        task = deepcopy(self.task)
        progress = next(c for c in task["contributions"] if c["role"] == "progress")
        changed = {progress["message_id"]}
        visible = changed | {task["task"]["declaration"]["message_id"], task["anchor"]["message_id"]}
        task["contributions"] = [c for c in task["contributions"] if c["message_id"] in visible]
        task["task"]["events"] = []
        context = self.window(changed, visible)
        report = normalize_events({"topics": [task], "bindings": []}, context)
        with self.factory.begin() as session:
            original = deepcopy(self.oral(session).fields["assignee"])
            self.assertNotIn(original["evidence"]["message_id"], visible)
            self.publish(session, context, report)
            oral = self.oral(session)
            self.assertEqual(oral.fields["assignee"], original)
            self.assertIn(original["evidence"]["quote"], oral.desired_fields["说明"])
            self.assertEqual(set(oral.fields["source_message_ids"]), set(oral.fields["source_observations"]))
            self.assertEqual(oral.fields["source_observations"][original["evidence"]["message_id"]],
                             session.get(FeishuMessage, (self.settings.app_id, original["evidence"]["message_id"])).last_observation_id)

    def test_withdraw_only_affected_sources(self):
        with self.factory.begin() as session:
            duty = session.scalar(select(Responsibility).where(Responsibility.active))
            source_id = duty.data["evidence"]["message_id"]
            anchor = self.task["task"]["declaration"]["message_id"]
            self.assertNotEqual(source_id, anchor)
            for withdrawn in [source_id, anchor]:
                context = self.window({withdrawn}, {withdrawn})
                context["messages"] = [{**context["messages"][0], "deleted": True}]
                session.get(FeishuMessage, (self.settings.app_id, withdrawn)).deleted = True
                self.publish(session, context, {"topics": [], "bindings": []}, {"duties": [], "assignments": []})
                self.assertFalse(duty.active)
                self.assertEqual(self.oral(session).active, withdrawn != anchor)
            self.assertFalse(session.get(ConversationTopic, self.topic_id).active)

    def test_one_batch_withdraws_multiple_topics(self):
        subjects = [t for t in self.report["topics"] if t["kind"] == "chitchat"][:2]
        self.assertEqual(len(subjects), 2)
        identifiers = [topic_identity(self.context, t) for t in subjects]
        changed = {t["anchor"]["message_id"] for t in subjects}
        context = self.window(changed, changed)
        context["messages"] = [{**m, "deleted": True} for m in context["messages"]]
        with self.factory.begin() as session:
            for target in changed:
                session.get(FeishuMessage, (self.settings.app_id, target)).deleted = True
            self.publish(session, context, {"topics": [], "bindings": []})
            self.assertTrue(all(not session.get(ConversationTopic, i).active for i in identifiers))
            self.assertTrue(self.oral(session).active)

    def test_planner_rechecks_archived_duty_against_real_source_and_roster(self):
        sample = live_sample()
        ctx = deepcopy(sample["context"])
        directory = sample["checkpoints"][-1]["state"]["directory"]
        prior = duty_snapshot(sample["result"]["conversation"], ctx, directory)
        candidate = next(d for d in prior if d["status"] == "eligible")
        ctx.update(window={"changed_message_ids": []}, messages=[],
                   duty_sources={m["message_id"]: deepcopy(m) for m in sample["context"]["messages"]},
                   business_context={"responsibilities": prior})
        carried = duty_snapshot({"topics": []}, ctx, directory)
        carried_duty = next(d for d in carried if d["id"] == candidate["id"])
        self.assertEqual((carried_duty["person"], carried_duty["status"]), (candidate["person"], "eligible"))
        ctx["duty_sources"][candidate["evidence"]["message_id"]]["deleted"] = True
        self.assertNotIn(candidate["id"], {d["id"] for d in duty_snapshot({"topics": []}, ctx, directory)})
