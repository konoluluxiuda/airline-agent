"""Opt-in Chinese aftersales comparison and manual review."""

from airline_chinese_web import ChineseBusinessService
from support_workbench.airline.cancellation import CancellationMixin
from support_workbench.airline.contracts import AirlineError
from support_workbench.airline.manual_review import ManualReviewMixin
from support_workbench.airline.service import guarded


_CHANGE_REJECTIONS = {
    "flight_unavailable", "insufficient_seats", "no_change", "outside_booking_window",
    "policy_denied", "reservation_cancelled", "unsupported_cabin", "unsupported_itinerary",
}


class ChineseAftersalesService(ManualReviewMixin, CancellationMixin, ChineseBusinessService):
    @guarded
    def compare_aftersales(self, actor, reservation_id, target_date, flight_number, cabin, reason):
        with self.repository.transaction(self.workspace) as tx:
            member = self._member(tx, actor, {"traveler"})
            row = self._reservation(tx, member, reservation_id)
            try:
                change = self._preview_change(tx, member, row, target_date, flight_number, cabin)
            except AirlineError as error:
                if error.code not in _CHANGE_REJECTIONS:
                    raise
                change = {"status": "rejected", "code": error.code}
            return {
                "reservation_id": row["id"], "reservation_version": row["version"],
                "change": change, "cancellation": self._cancellation_preview(tx, row, reason),
            }
