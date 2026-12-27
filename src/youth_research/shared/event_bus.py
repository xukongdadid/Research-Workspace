from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class AppEventBus(QObject):
    task_created = Signal(str)
    task_updated = Signal(str)
    task_completed = Signal(str)
    calendar_event_changed = Signal(str)
    paper_status_changed = Signal(str)
    advisor_item_changed = Signal(str)
    finance_transaction_changed = Signal(str)
    review_completed = Signal(str)
    attachment_verified = Signal(str)
    reminder_service_status_changed = Signal(str)

    generic_event = Signal(str, str)

    def publish(self, event_name: str, payload_id: str = "") -> None:
        self.generic_event.emit(event_name, payload_id)
