"""Optional Gateway client. All mutable state is held by the ARMs management API."""
import asyncio
import logging
import re
import signal
from datetime import datetime
from functools import wraps
from pathlib import Path

import httpx

from .config import setting
from .discord_api import COMMANDS
from .discord_vocab import CHOICES, CONFLICT_CHOICES, LATER_HINT, IGNORE_HINT, policy_text, reason_text
from .discord_routes import configured_routes
from .sources import JST

LOG = logging.getLogger(__name__)
CONFIDENCE_NAMES = {"high": "高", "medium": "中", "low": "低", "external_only": "外部情報のみ"}
STATES = {"unanswered": "未回答", "excluded": "除外", "selected": "録画対象",
          "eligible": "受信・契約条件を確認済み", "review": "受信・契約条件を確認待ち",
          "excluded_reception": "受信対象外", "unknown": "受信未確認"}


def choice_response(result, action):
    if result.is_success:
        data = result.json()
        title = str(data.get("title") or "作品")[:160]
        verb = "設定済みです" if data.get("status") == "already_applied" else "設定しました"
        message = (f'「{title}」を「{CHOICES[action]}」に{verb}。'
                   if action != "later" else f'「{title}」は「あとで」として受け付けました。')
        hint = LATER_HINT if action == "later" else IGNORE_HINT if action == "ignore" else ""
        return message + "Webの作品ライブラリで確認・変更できます。" + hint
    # Never echo an arbitrary server body (it may contain internal details).
    if result.status_code == 409:
        try:
            detail = result.json().get("detail")
            if isinstance(detail, str):
                return detail[:700]
        except ValueError:
            pass
    causes = {403: "操作権限または通知先の設定が一致しません。管理者に設定の確認を依頼してください。",
              404: "Discord連携APIが有効ではありません。管理者に連携設定の確認を依頼してください。",
              422: "通知ボタンの情報が不正です。Webの作品ライブラリで方針を設定してください。"}
    return "録画方針を保存できません。" + causes.get(result.status_code,
        "ARMsの保存処理でエラーが発生しました。同じボタンを再試行し、続く場合は管理者に確認を依頼してください。")


def episode_text(episode):
    return f" 第{episode}話" if episode else ""


def cancel_response(result):
    if not result.is_success:
        if result.status_code == 409:
            try:
                detail = result.json().get("detail")
                if isinstance(detail, str):
                    return detail[:700]
            except ValueError:
                pass
        causes = {403: "操作権限または通知先の設定が一致しません。管理者に設定の確認を依頼してください。",
                  404: "Discord連携APIが有効ではありません。管理者に連携設定の確認を依頼してください。"}
        return "取消を実行できません。" + causes.get(result.status_code, "同じボタンを再試行し、続く場合はWebの録画管理で確認してください。")
    data = result.json()
    name = f'「{str(data.get("title") or "作品")[:120]}{episode_text(data.get("episode"))}」'
    policy = "録画対象から除外しました（Webでは「除外」）。" if data.get("policy") == "excluded" else "話数を特定できないため方針は変更していません。"
    if data.get("reservation") == "cancelled":
        return f"{name}: {policy}EPGStationの予約も取り消しました。"
    if data.get("reservation") == "uncertain":
        return f"{name}: {policy}EPGStationでの取消結果を確認できていません。Webの録画管理で予約の状態を確認してください。"
    why = f'理由: {data["reason"]}。' if data.get("reason") else ""
    return (f"{name}: {policy}ただしEPGStationの予約は残っています。{why}"
            "取り消すには、Webで「新規予約を停止」したあと録画管理から取消してください。")


def conflict_response(result, answer):
    if not result.is_success:
        if result.status_code == 409:
            try:
                detail = result.json().get("detail")
                if isinstance(detail, str):
                    return detail[:700]
            except ValueError:
                pass
        return "回答を保存できません。" + {403: "操作権限または通知先の設定が一致しません。",
                                      404: "Discord連携APIが有効ではありません。"}.get(
            result.status_code, "同じボタンを再試行し、続く場合はWebで確認してください。")
    data = result.json()
    first, second = (str(data.get("titles", {}).get(key) or "作品")[:80] for key in ("a", "b"))
    label = {"a": f"A「{first}」を優先", "b": f"B「{second}」を優先",
             "both": f"A「{first}」とB「{second}」を代替枠へ"}[answer]
    verb = "設定済みです" if data.get("status") == "already_applied" else "保存しました"
    holds = data.get("holds") or []
    if not holds:
        return f"{label}に{verb}。次回の判定から反映されます。予約はこの操作では変更しません。"
    lines = [f"{label}に{verb}。次回の判定から反映されます。"]
    for hold in holds:
        name = f'「{str(hold.get("title") or "予約")[:80]}」'
        kind = "代替枠の予約" if hold.get("role") == "fallback" else "予約"
        if hold["result"] == "cancelled":
            lines.append(f"{name}の{kind}をEPGStationで取り消しました。")
        elif hold["result"] == "uncertain":
            lines.append(f"{name}の{kind}の取消結果を確認できていません。Webの録画管理で状態を確認してください。")
        else:
            why = f'（{hold["reason"]}）' if hold.get("reason") else ""
            lines.append(f"{name}の{kind}は残っています{why}。")
    if any(hold["result"] != "cancelled" for hold in holds):
        lines.append("予約を取り消すには、Webで「新規予約を停止」した状態で、同じボタンをもう一度押してください。")
    return "\n".join(lines)[:1900]


def date_text(value):
    if not value:
        return "放送予定未確認"
    instant = datetime.fromtimestamp(value / 1000, JST) if isinstance(value, int) else datetime.fromisoformat(value)
    return instant.astimezone(JST).strftime("%m/%d %H:%M")


def gb(value):
    return "未確認" if value is None else f"{value / 10**9:.1f} GB"


def season_text(row):
    source = "EPGで検知" if row["source"] == "epg" else "外部情報のみ"
    channel = row.get("epg_channel") or row.get("channel") or "放送局未確認"
    airing = row.get("epg_start") or row.get("start")
    air_text = "EPG放送予定未確認" if source == "外部情報のみ" else "EPG放送枠あり"
    reception = "受信対象外" if row["reception"] == "excluded" else STATES.get(row["reception"], "受信未確認")
    label = STATES[row["state"]]
    if row.get("scope") == "first" and row["state"] == "selected":
        label += "（第1話だけ）"
    return f'{row["title"]} · {label}\n{source} · {channel} {date_text(airing)} · {air_text} · {reception}'


def listing(command, data):
    status = data["status"]
    if command in {"season", "new"}:
        rows = [season_text(row) for row in data["rows"]]
    elif command in {"today", "schedule"}:
        rows = [f'{date_text(row["start"])} {row["name"]} {row.get("channel") or ""}'
                + (f' · 録画 {row["record"] or "未確認"} · 変換 {row["encode"] or "未確認"}' if command == "today" else "")
                for row in data["rows"]]
    elif command == "favorite":
        rows = [row["title"] for row in data["rows"]]
    elif command == "storage":
        storage = status["storage"]
        rows = [f'空き {gb(storage["free"])} / 総容量 {gb(storage["capacity"])}',
                f'予約・変換を見込んだ空き {gb(storage.get("projected_free"))}']
    elif command == "queue":
        monitor = status["safety"]["monitor"]
        rows = [f'待機 {monitor.get("pending", "未確認")} · 変換中 {monitor.get("working", "未確認")}']
    elif command == "status":
        safety = status["safety"]
        rows = [f'自動録画 {"オン" if safety["auto"] else "オフ"}',
                f'新規予約 {safety["reason"] or "許可"}',
                f'最終同期 {status["sync"] or "未確認"}',
                f'ワーカー {safety["monitor"].get("worker") or "未確認"}']
    else:
        rows = [f"/{name} {label}" for name, label in data["help"].items()]
    rows = rows or ["該当なし"]
    return ("**" + data["label"] + "**\n" + "\n\n".join(line[:280] for line in rows))[:1900]


def clip(text, size):
    text = str(text)
    return text if len(text) <= size else text[:size - 1] + "…"


def fit(body, footer, limit=1700):
    """Join body and footer within Discord's limit. Only the body is shortened: the footer holds the link and instructions."""
    room = limit - len(footer.encode("utf-16-le")) // 2 - 1
    units = body.encode("utf-16-le")
    if len(units) // 2 > room:
        body = units[:max(room, 0) * 2].decode("utf-16-le", errors="ignore")[:-1] + "…"
    return body + footer


def morning_text(data):
    items = data["items"]
    lines = [f'{index + 1}. {date_text(row["start"])} {clip(row.get("channel") or "放送局未確認", 16)} '
             f'{clip(row.get("title") or row.get("name") or "番組名未確認", 40)}{episode_text(row.get("episode"))}'
             + ("" if row.get("cancellable") else "（ARMs管理外・ここでは取消不可）") for index, row in enumerate(items)]
    heading = f'**本日の録画予定 {data["date"]}**（翌朝5時まで・{data["total"]}件）'
    if not items:
        return heading + "\n録画予定はありません。", ""
    footer = ""
    if data["total"] > len(items):
        where = clip(data.get("web_url") or "Webの録画管理", 200)
        footer += f'\n他{data["total"] - len(items)}件は {where} で確認できます。'
    if not data.get("fresh"):
        footer += f'\n⚠ 最終同期が古い可能性があります（{date_text(data.get("sync"))}）。実際の予約はEPGStationで確認してください。'
    footer += ("\n「取消」を押すと、その話を録画対象から除外し、EPGStationの予約取消を試みます。"
               "予約の取消は新規予約の停止中のみ実行できます。")
    return heading + "\n" + "\n".join(lines), footer


def side_text(label, side):
    name = f'{clip(side["title"], 50)}{episode_text(side.get("episode"))}'
    role = "現在の自動判定ではこちらを録画します" if side["role"] == "keeper" else (
        "現在の自動判定では録画できません" if not side.get("fallback") else
        f'現在の自動判定では代替枠（{date_text(side["fallback"]["start"])} {clip(side["fallback"].get("channel") or "", 16)}）に回ります')
    return f'**{label}**: {name}（{date_text(side["start"])}・{clip(side.get("channel") or "放送局未確認", 16)}）\n　{role}（代替の放送枠 {side["alternatives"]}件）'


def conflict_text(data):
    a, b = data["a"], data["b"]
    footer = (f'\nA（{date_text(a["start"])}・{clip(a.get("channel") or "放送局未確認", 16)}）とB（{date_text(b["start"])}・{clip(b.get("channel") or "放送局未確認", 16)}）が競合しています。どちらを優先しますか？\n'
              "無回答の場合は現在の自動判定のままです。「両方代替枠で」は、両方の作品を別の放送枠に回します（代替の放送枠がある場合のみ）。")
    return f'**録画枠の競合確認**\n{side_text("A", a)}\n{side_text("B", b)}', footer


def notification(item):
    identifier, kind, data = item["id"], item["kind"], item["payload"]
    if kind in {"premiere", "reminder", "continuation"}:
        heading = {"premiere": "新作を検知しました", "reminder": "初回放送前の確認", "continuation": "お気に入り作品の続編"}[kind]
        genre = data.get("genre") or "・".join(data.get("epg_genres") or ()) or "未確認"
        overview = data.get("epg_overview")
        if overview:
            safe_text = re.sub(r"([\\*_~`|>\[\]()<>])", r"\\\1", overview)
            summary = f'{data["epg_overview_label"]}（EPG）\n{safe_text}'
        else:
            summary = f'作品紹介\n{data["summary"]}' if data.get("summary") else "番組概要なし"
        message = (f"**{heading}**\n{season_text(data)}\n"
                   f'現在の方針: {policy_text(data)}\n'
                   f'判定根拠: {"・".join(reason_text(code) for code in data.get("evidence", [])) or "未確認"}\n'
                   f'シーズン {data.get("season") or "未確認"} · 識別 {CONFIDENCE_NAMES.get(data["confidence"], "未確認")}\n'
                   f'ジャンル {genre} · 対象年齢 {data.get("age") or "未確認"}\n{summary}')
    elif kind in {"daily", "test_daily"}:
        lines = [f'{row["name"]} {row.get("episode") or ""} {row["channel"] or ""}' for row in data["recordings"]]
        tomorrow = [f'{date_text(row["start"])} {row["name"]}' for row in data["upcoming"]]
        message = (f'**録画レポート {data["date"]}**\n録画 {data["record_counts"]} · 変換 {data["encode_counts"]}\n'
                   f'重複回避 {data["duplicate"] if data["duplicate"] is not None else "未確認"} · 容量増加 {gb(data["storage_growth"])}'
                   f' · NAS空き {gb(data["health"]["storage"]["free"])}\n'
                   f'安全制御 {data["health"]["safety"]["reason"] or "正常"}\n'
                   + "\n".join(lines) + "\n**翌日の録画予定**\n" + "\n".join(tomorrow))
        if kind == "test_daily":
            message = "【テスト・架空データ】\n" + message
    elif kind == "capacity":
        name = {"warning": "警告", "danger": "危険"}[data["value"]]
        message = (f'**録画ストレージの使用率：{name}**\n'
                   f'使用率 {data["used_percent"]:.1f}% · 空き {gb(data["free_bytes"])} / 総容量 {gb(data["total_bytes"])}\n'
                   f'閾値 警告{data["warning_percent"]}% · 危険{data["danger_percent"]}%（超過: {name}{data[data["value"] + "_percent"]}%）\n'
                   f'{date_text(data["at"] * 1000)} 時点 · 不要な録画の整理を検討してください')
    elif kind == "morning":
        message = fit(*morning_text(data))
    elif kind == "conflict":
        message = fit(*conflict_text(data))
    elif kind == "test":
        message = "【テスト】ARMsからの配信確認"
    elif kind == "result":
        message = f'**{data["target"]}結果**\n{data["name"]} · {data["value"]} · {date_text(data["at"] * 1000)}'
    else:
        message = (f'**{data["target"]} {"復旧" if data["value"] == "ok" else data["value"]}**\n'
                   f'{date_text(data["at"] * 1000)} · {data["impact"]}\n'
                   f'安全制御 {data["safety"] or "正常"} · {data["check"]}')
        if kind == "storage":
            message += f'\n空き {gb(data["storage"]["free"])} · 予約を見込んだ空き {gb(data["storage"]["projected_free"])}'
    bounded = message.encode("utf-16-le")[:3400].decode("utf-16-le", errors="ignore")
    if bounded != message:
        bounded = bounded[:-1] + "…"
    payload = {"content": bounded + f"\n`arms:{identifier}`", "nonce": identifier,
               "enforce_nonce": True, "allowed_mentions": {"parse": []}}
    if kind == "morning":
        payload["components"] = [{"type": 1, "components": [
            {"type": 2, "style": 2, "label": f'取消 {index + 1}. {row.get("title") or row.get("name")}{episode_text(row.get("episode"))}'[:80],
             "custom_id": f"arms-cancel:{identifier}:{index}"}
            for index, row in enumerate(data["items"][start:start + 5], start) if row.get("cancellable")]}
            for start in range(0, len(data["items"]), 5)]
        payload["components"] = [row for row in payload["components"] if row["components"]]
        if not payload["components"]:
            del payload["components"]
    if kind == "conflict":
        both = data["a"]["alternatives"] and data["b"]["alternatives"]
        labels = {"a": f'A優先: {data["a"]["title"]}', "b": f'B優先: {data["b"]["title"]}', "both": CONFLICT_CHOICES["both"]}
        payload["components"] = [{"type": 1, "components": [
            {"type": 2, "style": 1 if key != "both" else 2, "label": labels[key][:80], "custom_id": f"arms-conflict:{identifier}:{key}"}
            for key in CONFLICT_CHOICES if key != "both" or both]}]
    if kind in {"premiere", "reminder", "continuation"}:
        payload["content"] += "\nボタンで方針を変更できます。未回答の作品は「あとで」の後も初回放送24時間前以降に最大1回再通知（再通知設定が有効・初回通知から4時間以上経過時）。「除外」はこの作品の再通知を停止します。"
        payload["components"] = [{"type": 1, "components": [
            {"type": 2, "style": 4 if key == "ignore" else 2, "label": ("変更: " if data.get("policy") else "") + label, "custom_id": f"arms:{identifier}:{key}"}
            for key, label in CHOICES.items()]}]
    return payload


async def deliver(api, discord, target, item):
    status, message = "check", None
    payload = notification(item)
    channel = f'/channels/{target["channel"]}/messages'
    try:
        if item["reconcile"]:
            history = await discord.get(channel, params={"limit": 100})
            history.raise_for_status()
            user = await discord.get("/users/@me")
            user.raise_for_status()
            message = next((row["id"] for row in history.json() if row["author"]["id"] == user.json()["id"] and
                            row["content"].endswith(f'`arms:{item["id"]}`')), None)
            status = "sent" if message else "manual"
        else:
            result = await discord.post(channel, json=payload)
            if result.is_success:
                status, message = "sent", result.json()["id"]
            elif result.status_code == 429:
                status = "retry"
            elif result.status_code in {400, 401, 403, 404}:
                status = "manual"
    except (httpx.HTTPError, ValueError, KeyError):
        LOG.warning("Discord delivery requires reconciliation")
    receipt = await api.post("receipt", json=target | {"id": item["id"], "lease": item["lease"],
                                                        "state": status, "message": message})
    receipt.raise_for_status()


class GatewayLifecycle:
    """Stop accepting work, finish in-flight operations, then close the Gateway."""

    def __init__(self, drain_timeout=5, close_timeout=3):
        self.stopping = asyncio.Event()
        self.tasks = set()
        self.drain_timeout = drain_timeout
        self.close_timeout = close_timeout

    def track(self, handler):
        @wraps(handler)
        async def tracked(*args, **kwargs):
            if self.stopping.is_set():
                return
            task = asyncio.current_task()
            self.tasks.add(task)
            try:
                return await handler(*args, **kwargs)
            finally:
                self.tasks.discard(task)
        return tracked

    async def run(self, client, token):
        loop = asyncio.get_running_loop()
        signals = (signal.SIGTERM, signal.SIGINT)
        for signum in signals:
            loop.add_signal_handler(signum, self.stopping.set)
        gateway = asyncio.create_task(client.start(token), name="discord-gateway")
        stopping = asyncio.create_task(self.stopping.wait())
        try:
            await asyncio.wait((gateway, stopping), return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.stopping.set()
            stopping.cancel()
            if self.tasks:
                _, overdue = await asyncio.wait(self.tasks.copy(), timeout=self.drain_timeout)
                for task in overdue:
                    task.cancel()
                # A cancelled delivery leaves its lease in SQLite. A new worker reconciles
                # ambiguous sends against Discord history before it considers a retry.
                await asyncio.gather(*overdue, return_exceptions=True)
            if not gateway.done() and not client.is_ready():
                gateway.cancel()
                await asyncio.gather(gateway, return_exceptions=True)
            try:
                await asyncio.wait_for(client.close(), timeout=self.close_timeout)
            except TimeoutError:
                LOG.warning("Discord Gateway close timed out")
            finally:
                if not gateway.done():
                    gateway.cancel()
                await asyncio.gather(gateway, stopping, return_exceptions=True)
                for signum in signals:
                    loop.remove_signal_handler(signum)
        if not gateway.cancelled():
            # Surface connection or login failures so the supervisor can restart the bot.
            gateway.result()


async def main():
    import discord
    from discord import app_commands

    token = Path(setting("DISCORD_BOT_TOKEN_FILE")).read_text(encoding="utf-8").strip()
    secret = Path(setting("DISCORD_API_SECRET_FILE")).read_text(encoding="utf-8").strip()
    base = setting("DISCORD_API", "http://engine:8080").rstrip("/") + "/internal/discord/"
    routes = configured_routes()
    target = {"guild": routes.guild, "channel": routes.poll_channel}
    if not token or len(secret) < 32:
        raise ValueError("Incomplete Discord configuration")
    guild = discord.Object(id=int(routes.guild))
    intents = discord.Intents.none()
    intents.guilds = True
    mentions = discord.AllowedMentions.none()
    lifecycle = GatewayLifecycle()

    async with (
        httpx.AsyncClient(base_url=base, headers={"Authorization": "Bearer " + secret}, timeout=12, trust_env=False) as api,
        httpx.AsyncClient(base_url="https://discord.com/api/v10", headers={"Authorization": "Bot " + token,
                          "User-Agent": "DiscordBot (https://github.com/yotuba35/arms-anime, 0.3.0)"},
                          timeout=12, trust_env=False) as remote,
    ):
        def actor(interaction):
            return {"guild": str(interaction.guild_id), "channel": str(interaction.channel_id),
                    "user": str(interaction.user.id)}

        def allowed(interaction, channels=None):
            identity = actor(interaction)
            return routes.permits(identity["guild"], identity["channel"], identity["user"],
                                  channels if channels is not None else routes.command_channels)

        @lifecycle.track
        async def pulse():
            while not lifecycle.stopping.is_set():
                try:
                    result = await api.post("lease", json=target)
                    result.raise_for_status()
                    if item := result.json()["item"]:
                        destination = item["destination"]
                        if not routes.permits(destination["guild"], destination["channel"], None, routes.delivery_channels):
                            raise ValueError("Discord delivery destination does not match bot configuration")
                        await deliver(api, remote, destination, item)
                except (httpx.HTTPError, KeyError, ValueError):
                    LOG.warning("ARMs notification poll failed")
                try:
                    await asyncio.wait_for(lifecycle.stopping.wait(), timeout=20)
                except TimeoutError:
                    pass

        async def show(interaction, command, page=0, snapshot=None):
            if not allowed(interaction):
                await interaction.response.send_message("この場所またはユーザーには操作権限がありません。", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=interaction.type != discord.InteractionType.component)
            try:
                result = await api.post("query", json=actor(interaction) | {"command": command, "page": page,
                                                                            "snapshot": snapshot})
                if result.status_code == 409:
                    await interaction.followup.send("一覧が更新されました。コマンドを再実行してください。", ephemeral=True)
                    return
                result.raise_for_status()
                data = result.json()
            except (httpx.HTTPError, ValueError):
                await interaction.followup.send("現在ARMsに接続できません。", ephemeral=True)
                return
            view = discord.ui.View(timeout=None)
            if command in {"pause", "resume"}:
                view.add_item(discord.ui.Button(label="確認して実行",
                                                custom_id=f'arms-auto:{command}:{data["revision"]}'))
                await interaction.followup.send(f'自動録画の{COMMANDS[command].split("の")[-1]}を実行しますか？',
                                                ephemeral=True, view=view)
                return
            for offset, label in ((-1, "前へ"), (1, "次へ")):
                if (offset < 0 and page > 0) or (offset > 0 and data["more"]):
                    view.add_item(discord.ui.Button(label=label, custom_id=f'arms-page:{command}:{page + offset}:{data["snapshot"]}'))
            if interaction.type == discord.InteractionType.component:
                await interaction.edit_original_response(content=listing(command, data), view=view, allowed_mentions=mentions)
            else:
                await interaction.followup.send(listing(command, data), ephemeral=True, view=view, allowed_mentions=mentions)

        class Gateway(discord.Client):
            async def setup_hook(self):
                await tree.sync(guild=guild)
            async def on_ready(self):
                if not lifecycle.stopping.is_set() and not hasattr(self, "poller"):
                    self.poller = asyncio.create_task(pulse(), name="discord-notification-poller")

            @lifecycle.track
            async def on_interaction(self, interaction):
                if interaction.type != discord.InteractionType.component:
                    return
                custom = (interaction.data or {}).get("custom_id", "")
                fields = custom.split(":")
                if len(fields) == 4 and fields[0] == "arms-page" and fields[1] in COMMANDS and fields[2].isdigit():
                    await show(interaction, fields[1], int(fields[2]), fields[3])
                    return
                if len(fields) == 3 and fields[0] == "arms-auto" and fields[1] in {"pause", "resume"} and fields[2].isdigit():
                    if not allowed(interaction):
                        await interaction.response.send_message("操作権限がありません。", ephemeral=True)
                        return
                    await interaction.response.defer(ephemeral=True, thinking=True)
                    try:
                        result = await api.post("autocontrol", json=actor(interaction) | {
                            "revision": int(fields[2]), "action": fields[1], "interaction": str(interaction.id)})
                        message = "自動録画の設定を変更しました。" if result.is_success else "現在の状態では変更できません。"
                    except httpx.HTTPError:
                        message = "現在ARMsに接続できません。"
                    await interaction.followup.send(message, ephemeral=True)
                    return
                if len(fields) == 3 and fields[0] == "arms-cancel" and fields[2].isdigit():
                    if not allowed(interaction, routes.cancel_channels):
                        await interaction.response.send_message("操作権限がありません。", ephemeral=True)
                        return
                    await interaction.response.defer(ephemeral=True, thinking=True)
                    try:
                        result = await api.post("cancel", json=actor(interaction) | {
                            "notice": fields[1], "index": int(fields[2]), "interaction": str(interaction.id)}, timeout=60)
                        message = cancel_response(result)
                    except httpx.HTTPError:
                        message = "ARMsとの通信に失敗し、結果を確認できません。Webの録画管理で予約の状態を確認してください。"
                    await interaction.followup.send(message, ephemeral=True)
                    return
                if len(fields) == 3 and fields[0] == "arms-conflict" and fields[2] in CONFLICT_CHOICES:
                    if not allowed(interaction, routes.choice_channels):
                        await interaction.response.send_message("操作権限がありません。", ephemeral=True)
                        return
                    await interaction.response.defer(ephemeral=True, thinking=True)
                    try:
                        result = await api.post("conflict", json=actor(interaction) | {
                            "notice": fields[1], "answer": fields[2], "interaction": str(interaction.id)})
                        message = conflict_response(result, fields[2])
                    except httpx.HTTPError:
                        message = "ARMsとの通信に失敗し、保存結果を確認できません。同じボタンを再試行してください。"
                    await interaction.followup.send(message, ephemeral=True)
                    return
                if len(fields) != 3 or fields[0] != "arms" or fields[2] not in CHOICES:
                    return
                if not allowed(interaction, routes.choice_channels):
                    await interaction.response.send_message("操作権限がありません。", ephemeral=True)
                    return
                await interaction.response.defer(ephemeral=True, thinking=True)
                try:
                    result = await api.post("choice", json=actor(interaction) | {"notice": fields[1], "action": fields[2],
                                                                                "interaction": str(interaction.id)})
                    message = choice_response(result, fields[2])
                except httpx.HTTPError:
                    message = "ARMsとの通信に失敗し、保存結果を確認できません。同じボタンを再試行してください。Webの作品ライブラリでも現在の方針を確認できます。"
                await interaction.followup.send(message, ephemeral=True)

        client = Gateway(intents=intents, allowed_mentions=mentions)
        tree = app_commands.CommandTree(client)

        def add(name, description):
            @lifecycle.track
            async def handler(interaction: discord.Interaction):
                await show(interaction, name)
            tree.add_command(app_commands.Command(name=name, description=description, callback=handler), guild=guild)

        for name, description in COMMANDS.items():
            add(name, description)
        if routes.test_only and setting("DISCORD_ALLOW_TEST") == "1":
            @lifecycle.track
            async def test(interaction: discord.Interaction, daily: bool = False):
                if not allowed(interaction, {routes.test}):
                    await interaction.response.send_message("試験用チャンネルを確認してください。", ephemeral=True)
                    return
                await interaction.response.defer(ephemeral=True, thinking=True)
                payload = actor(interaction) | {"interaction": str(interaction.id), "variant": "daily" if daily else "ping"}
                try:
                    result = await api.post("test-notice", json=payload)
                    result.raise_for_status()
                    message = "架空データの試験通知をキューに登録しました。"
                except httpx.HTTPError:
                    message = "試験通知を登録できませんでした。"
                await interaction.followup.send(message, ephemeral=True)
            tree.add_command(app_commands.Command(name="test", description="隔離環境の配信試験", callback=test), guild=guild)

        await lifecycle.run(client, token)


if __name__ == "__main__":
    asyncio.run(main())
