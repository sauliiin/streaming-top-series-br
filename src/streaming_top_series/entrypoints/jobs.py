"""Job orchestration shared by the Lambda handler and the CLI."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from ..application import ListSyncReport
from ..bootstrap import Services
from ..domain import Provider
from ..observability import Logger


@dataclass
class JobsOutcome:
    reports: list[ListSyncReport] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)


def run_jobs(
    services: Services, jobs: Iterable[str], providers: tuple[Provider, ...], *, dry_run: bool, log: Logger
) -> JobsOutcome:
    outcome = JobsOutcome()
    jobs = tuple(jobs)
    by_job = {"series": services.series, "movies": services.movies}
    for job in jobs:
        if job == "recommendations":
            if services.recommendations is None:
                log("recommendations_unavailable", level="WARNING", reason="MDBList and IMDb ratings required")
                if not dry_run or len(jobs) == 1:
                    outcome.failures.append("recommendations:configuration")
                continue
            report = services.recommendations.run(dry_run=dry_run)
        else:
            report = by_job[job].run(providers, dry_run=dry_run)
        outcome.reports.append(report)
        outcome.failures += [f"{job}:{failure}" for failure in report.failed]
        if services.site and not (job == "recommendations" and report.failed):
            try:
                services.site.publish(report)
            except Exception as exc:  # noqa: BLE001 - the list sync already succeeded; report and move on
                log("site_publish_failed", level="ERROR", feed=job, error=f"{type(exc).__name__}: {exc}")
                outcome.failures.append(f"site:{job}")
    return outcome
