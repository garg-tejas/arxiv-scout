import unittest

from models.enums import (
    AllowedAction,
    ArtifactStatusValue,
    ArtifactType,
    CheckpointType,
    PhaseType,
    SessionStatus,
)
from models.papers import CuratedPaper
from models.session import SessionSnapshot
from workflows import transitions


def at_shortlist_review() -> SessionSnapshot:
    snapshot = SessionSnapshot(session_id="s")
    transitions.wait_for_input(
        snapshot,
        phase=PhaseType.DISCOVERY,
        checkpoint=CheckpointType.SHORTLIST_REVIEW,
        message="review",
        actions=transitions.SHORTLIST_ACTIONS,
    )
    return snapshot


class TransitionTests(unittest.TestCase):
    def test_begin_marks_running_and_clears_what_the_user_could_do(self):
        snapshot = at_shortlist_review()
        transitions.begin(
            snapshot, PhaseType.ANALYSIS, pending=[ArtifactType.PAPER_ANALYSIS]
        )
        self.assertEqual(snapshot.status, SessionStatus.RUNNING)
        self.assertEqual(snapshot.allowed_actions, [])
        self.assertIsNone(snapshot.pending_interrupt)
        self.assertEqual(
            snapshot.artifact_status["paper_analysis"], ArtifactStatusValue.PENDING
        )

    def test_fail_returns_to_the_checkpoint_before_the_step_and_fails_pending_artifacts(
        self,
    ):
        snapshot = at_shortlist_review()
        transitions.begin(
            snapshot, PhaseType.ANALYSIS, pending=transitions.ANALYSIS_ARTIFACTS
        )
        transitions.fail(snapshot)
        self.assertEqual(snapshot.status, SessionStatus.ERROR)
        self.assertEqual(snapshot.current_checkpoint, CheckpointType.SHORTLIST_REVIEW)
        self.assertEqual(snapshot.allowed_actions, list(transitions.SHORTLIST_ACTIONS))
        self.assertEqual(
            snapshot.artifact_status["citation_graph"], ArtifactStatusValue.FAILED
        )

    def test_wait_for_input_discards_the_resume_point(self):
        snapshot = at_shortlist_review()
        transitions.begin(snapshot, PhaseType.DISCOVERY)
        transitions.wait_for_input(
            snapshot,
            phase=PhaseType.DISCOVERY,
            checkpoint=CheckpointType.SHORTLIST_REVIEW,
            message="again",
            actions=transitions.SHORTLIST_ACTIONS,
        )
        self.assertIsNone(snapshot.resume_point)
        self.assertEqual(snapshot.status, SessionStatus.WAITING_FOR_INPUT)

    def test_resetting_discovery_clears_every_downstream_result(self):
        snapshot = at_shortlist_review()
        snapshot.approved_papers = ["p"]
        snapshot.approved_paper_details = [CuratedPaper(paper_id="p", title="t")]
        snapshot.analysis_summary.completed = True
        transitions.reset_discovery(snapshot, "new topic")
        self.assertEqual(snapshot.topic, "new topic")
        self.assertEqual(snapshot.approved_paper_details, [])
        self.assertFalse(snapshot.analysis_summary.completed)

    def test_failed_survey_without_a_document_offers_a_restart(self):
        snapshot = at_shortlist_review()
        snapshot.analysis_summary.completed = True
        transitions.begin(snapshot, PhaseType.SURVEY)
        transitions.fail(snapshot)
        self.assertEqual(snapshot.allowed_actions, [AllowedAction.START_SURVEY])


if __name__ == "__main__":
    unittest.main()
