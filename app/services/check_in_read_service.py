from datetime import datetime

from app.domain.entities import CheckInRecord, User
from app.domain.errors import CheckInNotFound
from app.domain.ports import CheckInRepository
from app.services.authorization import require_admin, require_owner_or_admin, scope_user_id


class CheckInReadService:
    """Read and administrative history operations for check-in records.

    Separated from `CheckInService` so history endpoints (`GET`/`DELETE /checkins`)
    have zero dependency on `FaceEmbedder` and never trigger ML model loading.
    """

    def __init__(self, check_ins: CheckInRepository) -> None:
        self._check_ins = check_ins

    def get_check_in(self, record_id: int) -> CheckInRecord:
        record = self._check_ins.get(record_id)
        if record is None:
            raise CheckInNotFound(f"Check-in {record_id} was not found")
        return record

    def get_check_in_for(self, requester: User, record_id: int) -> CheckInRecord:
        record = self.get_check_in(record_id)
        require_owner_or_admin(requester, owner_id=record.user_id)
        return record

    def list_check_ins(
        self,
        *,
        user_id: int | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 50,
    ) -> list[CheckInRecord]:
        return self._check_ins.list(user_id=user_id, start=start, end=end, limit=limit)

    def list_check_ins_for(
        self,
        requester: User,
        *,
        user_id: int | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 50,
    ) -> list[CheckInRecord]:
        scoped_user_id = scope_user_id(requester, requested_user_id=user_id)
        return self.list_check_ins(
            user_id=scoped_user_id,
            start=start,
            end=end,
            limit=limit,
        )

    def delete_check_in(self, record_id: int) -> None:
        self.get_check_in(record_id)
        self._check_ins.delete(record_id)

    def delete_check_in_for(self, requester: User, record_id: int) -> None:
        record = self.get_check_in(record_id)
        require_admin(requester)
        self._check_ins.delete(record.id)
