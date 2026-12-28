"""录像同步预留模块。

第一期不解析视频，仅约定统一的数据结构与映射函数，供未来的 OBS 录像同步模块使用。
与心率采集 / 事件记录模块解耦：未来只需实现一个 VideoSyncProvider 即可接入。

时间关系（后续实现音轨识别时使用）：
    video_time_ms = (event.timestamp_epoch - video_start_epoch) * 1000 - video_offset_ms
其中 video_offset_ms 包含 OBS 采集延迟、音效输出延迟、剪辑偏移等综合修正量，可为负。
事件行里保存的 timestamp_epoch / elapsed_ms / sound_play_timestamp / id 即为同步锚点。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

from .database import Database


@dataclass
class EventSyncMarker:
    event_id: str
    event_name: str
    timestamp_utc: str
    timestamp_epoch: float
    elapsed_ms: Optional[int]
    sound_played: bool
    sound_play_timestamp: Optional[str]


@dataclass
class VideoSyncLink:
    session_id: str
    video_path: str = ""
    video_start_utc: str = ""
    video_offset_ms: int = 0
    markers: list[EventSyncMarker] = field(default_factory=list)


class VideoSyncProvider:
    """录像同步提供者接口（未来实现）。"""

    def open(self, session_id: str) -> VideoSyncLink:  # pragma: no cover - interface
        raise NotImplementedError

    def video_time_ms(self, link: VideoSyncLink, event_epoch: float) -> Optional[float]:  # pragma: no cover
        raise NotImplementedError

    def seek_target_ms(self, link: VideoSyncLink, event_id: str) -> Optional[float]:  # pragma: no cover
        raise NotImplementedError


def _parse_iso_epoch(text: str) -> Optional[float]:
    if not text:
        return None
    from datetime import datetime, timezone
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except Exception:  # noqa: BLE001
        return None


def get_video_sync_link(db: Database, session_id: str) -> VideoSyncLink:
    sess = db.get_session(session_id)
    if not sess:
        raise ValueError(f"session not found: {session_id}")
    markers = [
        EventSyncMarker(
            event_id=e["id"], event_name=e["event_name_snapshot"],
            timestamp_utc=e["timestamp_utc"], timestamp_epoch=e["timestamp_epoch"],
            elapsed_ms=e.get("elapsed_ms"), sound_played=bool(e.get("sound_played")),
            sound_play_timestamp=e.get("sound_play_timestamp"))
        for e in db.list_events(session_id)
    ]
    return VideoSyncLink(
        session_id=session_id,
        video_path=sess.get("video_path") or "",
        video_start_utc=sess.get("video_start_utc") or "",
        video_offset_ms=int(sess.get("video_offset_ms") or 0),
        markers=markers)


def set_video_sync_link(db: Database, session_id: str, video_path: str = "",
                        video_start_utc: str = "", video_offset_ms: int = 0) -> None:
    db.update_session(session_id, video_path=video_path, video_start_utc=video_start_utc,
                      video_offset_ms=int(video_offset_ms))


def map_epoch_to_video_ms(link: VideoSyncLink, event_epoch: float) -> Optional[float]:
    """把事件系统时间映射到录像时间轴（毫秒）；缺少录像起始时间时返回 None。"""
    start = _parse_iso_epoch(link.video_start_utc)
    if start is None:
        return None
    return (event_epoch - start) * 1000.0 - link.video_offset_ms


def as_dict(link: VideoSyncLink) -> dict:
    return asdict(link)
