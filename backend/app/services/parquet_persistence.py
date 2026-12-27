"""PostgreSQL persistence for Hive-partitioned Parquet files across ephemeral cloud restarts."""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ParquetPartitionModel
from app.services.historical_ingestor import drop_estimated_bars

logger = logging.getLogger(__name__)

_PARTITION_RE = re.compile(r"symbol=([A-Z0-9_&-]+)/year=(\d{4})/month=(\d{2})/data\.parquet$")
# What each file looked like when it was last saved or restored, so unchanged months are not sent again.
_saved_files: dict[Path, tuple[int, int]] = {}
DEFAULT_MAX_DB_BYTES = 650 * 1024 * 1024  # 650 MB safety cap for 1 GB free Postgres


async def save_parquet_dir_to_db(
    session: AsyncSession,
    parquet_dir: str | Path,
    symbol_filter: str | None = None,
    max_total_bytes: int = DEFAULT_MAX_DB_BYTES,
) -> int:
    """Persist local Hive-partitioned data.parquet files into Postgres up to max_total_bytes."""
    base = Path(parquet_dir)
    if not base.exists():
        return 0

    current_total = int(
        (await session.execute(select(func.coalesce(func.sum(ParquetPartitionModel.size_bytes), 0)))).scalar_one()
        or 0
    )

    saved = 0
    for file_path in sorted(base.rglob("data.parquet")):
        rel = file_path.relative_to(base).as_posix()
        m = _PARTITION_RE.match(rel)
        if not m:
            continue
        sym, year_s, month_s = m.group(1), m.group(2), m.group(3)
        if symbol_filter and sym != symbol_filter.upper():
            continue

        stat = file_path.stat()
        seen = (stat.st_mtime_ns, stat.st_size)
        if _saved_files.get(file_path) == seen:
            continue
        raw = await asyncio.to_thread(file_path.read_bytes)
        size = len(raw)
        if size == 0:
            continue
        key = f"{sym}/{year_s}/{month_s}"
        # Only the size: loading the row would download the whole old file.
        stored_size = (
            await session.execute(
                select(ParquetPartitionModel.size_bytes).where(ParquetPartitionModel.partition_key == key)
            )
        ).scalar_one_or_none()
        delta = size - (stored_size or 0)
        if current_total + delta > max_total_bytes:
            logger.warning(
                "Skipping Postgres Parquet backup for %s (%d bytes): exceeds %d MB budget.",
                key,
                size,
                max_total_bytes // (1024 * 1024),
            )
            continue

        if stored_size is None:
            session.add(
                ParquetPartitionModel(
                    partition_key=key,
                    symbol=sym,
                    year=int(year_s),
                    month=int(month_s),
                    size_bytes=size,
                    parquet_bytes=raw,
                )
            )
        else:
            await session.execute(
                update(ParquetPartitionModel)
                .where(ParquetPartitionModel.partition_key == key)
                .values(size_bytes=size, parquet_bytes=raw)
            )

        current_total += delta
        saved += 1
        # Commit & release each partition blob individually to stay well under 512MB RAM
        await session.commit()
        session.expunge_all()
        _saved_files[file_path] = seen

    return saved


async def remove_estimated_prices(session: AsyncSession, parquet_dir: str | Path) -> int:
    """Clear calculated prices stored by older versions, here and in the Postgres copy."""
    changed = await asyncio.to_thread(drop_estimated_bars, parquet_dir)
    for path in changed:
        m = _PARTITION_RE.match(path.relative_to(parquet_dir).as_posix())
        row = await session.get(ParquetPartitionModel, "/".join(m.groups())) if m else None
        if row is None:
            continue
        if path.exists():
            row.parquet_bytes = path.read_bytes()
            row.size_bytes = len(row.parquet_bytes)
        else:
            await session.delete(row)
        await session.commit()
        session.expunge_all()
    if changed:
        logger.info("Removed calculated prices from %d stored file(s).", len(changed))
    return len(changed)


async def restore_parquet_from_db(
    session: AsyncSession,
    parquet_dir: str | Path,
) -> int:
    """Restore persisted Parquet partitions one-by-one from Postgres to avoid OOM spikes."""
    base = Path(parquet_dir)
    base.mkdir(parents=True, exist_ok=True)
    meta_stmt = select(
        ParquetPartitionModel.partition_key,
        ParquetPartitionModel.symbol,
        ParquetPartitionModel.year,
        ParquetPartitionModel.month,
        ParquetPartitionModel.size_bytes,
    )
    metas = (await session.execute(meta_stmt)).all()
    restored = 0
    for key, sym, year, month, size_bytes in metas:
        target = (
            base
            / f"symbol={str(sym).upper()}"
            / f"year={int(year):04d}"
            / f"month={int(month):02d}"
            / "data.parquet"
        )
        if target.exists() and target.stat().st_size == int(size_bytes):
            continue
        blob = (
            await session.execute(
                select(ParquetPartitionModel.parquet_bytes).where(
                    ParquetPartitionModel.partition_key == key
                )
            )
        ).scalar_one_or_none()
        if blob is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_target = target.with_suffix(".writing")
        tmp_target.write_bytes(blob)
        tmp_target.replace(target)
        stat = target.stat()
        _saved_files[target] = (stat.st_mtime_ns, stat.st_size)
        restored += 1
    if restored > 0:
        logger.info("Restored %d Parquet partition(s) from PostgreSQL.", restored)
    return restored

