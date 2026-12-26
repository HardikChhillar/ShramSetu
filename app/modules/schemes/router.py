from fastapi import APIRouter

from app.core.clock import ist_date, utcnow
from app.modules.auth.deps import CurrentActor, Db
from app.modules.schemes import service
from app.modules.schemes.schemas import Answers, MatchesOut, SchemeOut
from app.modules.schemes.service import Matches

router = APIRouter(prefix="/api/v1", tags=["schemes"])


def shown(found: Matches) -> MatchesOut:
    groups = (
        ("MAY_BE_ELIGIBLE", found.may),
        ("UNKNOWN", found.ask),
        ("DOES_NOT_FIT", found.other),
    )
    return MatchesOut(
        schemes=[
            SchemeOut(
                id=m.scheme.id,
                result=result,
                name_en=m.scheme.name_en,
                name_hi=m.scheme.name_hi,
                help_en=m.scheme.help_en,
                help_hi=m.scheme.help_hi,
                papers_en=m.scheme.papers_en.splitlines(),
                papers_hi=m.scheme.papers_hi.splitlines(),
                source_url=m.scheme.source_url,
                last_checked=ist_date(m.scheme.checked_at),
                unknown=m.unknown,
                failed=m.failed,
            )
            for result, group in groups
            for m in group
            if m.scheme.checked_at
        ],
        questions=found.questions,
    )


@router.get("/schemes")
def schemes(session: Db, actor: CurrentActor) -> MatchesOut:
    return shown(service.matches(session, actor, {}, utcnow()))


@router.post("/schemes/match")
def with_answers(session: Db, actor: CurrentActor, body: Answers) -> MatchesOut:
    """A POST so that the answers do not end up in an address or a log."""
    return shown(service.matches(session, actor, body.answers, utcnow()))
