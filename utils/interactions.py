import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Awaitable, TypeVar

import discord

logger = logging.getLogger("InteractionTiming")

T = TypeVar("T")


def gateway_latency_ms(interaction: discord.Interaction) -> float:
    """Milliseconds elapsed between Discord creating the interaction and handler execution."""
    now = datetime.now(timezone.utc)
    delta_ms = (now - interaction.created_at).total_seconds() * 1000.0
    return max(0.0, delta_ms)


def log_interaction_timing(
    name: str,
    interaction: discord.Interaction,
    started_perf: float,
    gateway_ms: float,
    *,
    deferred: bool = False,
) -> None:
    bot_ms = (time.perf_counter() - started_perf) * 1000.0
    logger.info(
        f"[timing] {name}: bot={bot_ms:.1f}ms gateway={gateway_ms:.1f}ms "
        f"deferred={deferred} guild={interaction.guild_id}"
    )


def _consume_task_exception(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


async def run_with_defer_fallback(
    interaction: discord.Interaction,
    coro: Awaitable[T],
    *,
    ephemeral: bool = False,
    thinking: bool = True,
    max_wait: float = 1.3,
    deadline_budget: float = 1.8,
) -> tuple[T, bool]:
    """
    Run `coro` without immediately calling `interaction.response.defer()`.

    If `coro` completes within the remaining Discord ACK budget, returns
    `(result, False)` so the caller can reply directly via
    `interaction.response.send_message` / `edit_message`.

    Otherwise, calls `interaction.response.defer(...)` WITHOUT cancelling
    the in-flight task, awaits it to completion, and returns `(result, True)`
    so the caller can finish via `interaction.followup.send` /
    `interaction.edit_original_response`.
    """
    elapsed_s = gateway_latency_ms(interaction) / 1000.0
    wait_s = max(0.15, min(max_wait, deadline_budget - elapsed_s))

    task: asyncio.Task[T] = asyncio.create_task(coro)
    done, _ = await asyncio.wait({task}, timeout=wait_s)
    if task in done:
        return task.result(), False

    try:
        await interaction.response.defer(ephemeral=ephemeral, thinking=thinking)
    except BaseException:
        task.add_done_callback(_consume_task_exception)
        raise
    return await task, True
