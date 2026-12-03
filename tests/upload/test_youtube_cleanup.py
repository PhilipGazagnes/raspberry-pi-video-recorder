"""
YouTube playlist cleanup tests.

Rule: a playlist video older than N days with no like is deleted; a liked
(or too recent) video is kept. All with mocked APIs: nothing is deleted
for real.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from upload import RemoteVideo, UploadController, UploaderError, UploadStatus

# Implementation classes are imported directly on purpose: these tests
# check the implementations themselves (as test_upload_integration does).
from upload.implementations.mock_uploader import MockUploader
from upload.implementations.youtube_uploader import YouTubeUploader

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
PLAYLIST = "PLtest"


def _video(video_id: str, days_old: float, likes: Optional[int]) -> RemoteVideo:
    return RemoteVideo(
        video_id=video_id,
        title=f"Video {video_id}",
        published_at=NOW - timedelta(days=days_old),
        like_count=likes,
    )


def _controller(videos: List[RemoteVideo]) -> UploadController:
    mock = MockUploader(simulate_timing=False)
    mock.playlists[PLAYLIST] = videos
    return UploadController(uploader=mock, playlist_id=PLAYLIST)


def _deleted(controller: UploadController) -> List[str]:
    assert isinstance(controller.uploader, MockUploader)
    return controller.uploader.deleted_ids


def test_deletes_only_old_unliked_videos() -> None:
    controller = _controller(
        [
            _video("liked", days_old=30, likes=1),  # kept: has a like
            _video("recent", days_old=6, likes=0),  # kept: too recent
            _video("old", days_old=8, likes=0),  # deleted
            _video("hidden", days_old=30, likes=None),  # kept: likes unknown
        ],
    )

    deleted = controller.cleanup_unliked_videos(after_days=7, dry_run=False, now=NOW)

    assert deleted == ["old"]
    assert _deleted(controller) == ["old"]


def test_dry_run_deletes_nothing() -> None:
    controller = _controller([_video("old", days_old=8, likes=0)])

    would_delete = controller.cleanup_unliked_videos(
        after_days=7,
        dry_run=True,
        now=NOW,
    )

    assert would_delete == ["old"]
    assert _deleted(controller) == []


def test_no_playlist_does_nothing() -> None:
    mock = MockUploader(simulate_timing=False)
    controller = UploadController(uploader=mock, playlist_id=None)

    assert controller.cleanup_unliked_videos(dry_run=False, now=NOW) == []


def test_deletes_at_most_max_deletes_oldest_first() -> None:
    controller = _controller(
        [_video(f"v{days}", days_old=days, likes=0) for days in (8, 30, 20)],
    )

    deleted = controller.cleanup_unliked_videos(
        dry_run=False,
        now=NOW,
        max_deletes=2,
    )

    assert deleted == ["v30", "v20"]


class _QuotaExceededUploader(MockUploader):
    def delete_video(self, video_id: str) -> None:
        self.deleted_ids.append(video_id)  # record the attempt
        raise UploaderError("quota", status=UploadStatus.QUOTA_EXCEEDED)


def test_stops_on_quota_error() -> None:
    mock = _QuotaExceededUploader(simulate_timing=False)
    mock.playlists[PLAYLIST] = [
        _video(f"v{i}", days_old=10 + i, likes=0) for i in range(3)
    ]
    controller = UploadController(uploader=mock, playlist_id=PLAYLIST)

    deleted = controller.cleanup_unliked_videos(dry_run=False, now=NOW)

    assert deleted == []
    assert len(mock.deleted_ids) == 1  # no more attempts after the quota error


def test_unreadable_playlist_returns_none() -> None:
    class _Unreachable(MockUploader):
        def list_playlist_videos(self, playlist_id: str) -> List[RemoteVideo]:
            raise UploaderError("network down")

    controller = UploadController(
        uploader=_Unreachable(simulate_timing=False),
        playlist_id=PLAYLIST,
    )

    assert controller.cleanup_unliked_videos(now=NOW) is None


class _FakeRequest:
    def __init__(self, response: Dict[str, Any]):
        self.response = response

    def execute(self) -> Dict[str, Any]:
        return self.response


class _FakeYouTube:
    """Fake API: a playlist of 120 videos, served 50 per page."""

    def __init__(self) -> None:
        self.ids = [f"v{i}" for i in range(120)]
        self.videos_list_calls: List[int] = []

    def playlistItems(self) -> "_FakeYouTube":  # noqa: N802 (API name)
        return self

    def videos(self) -> "_FakeYouTube":
        return self

    def list(self, **kwargs: Any) -> _FakeRequest:
        if "playlistId" in kwargs:
            start = int(kwargs.get("pageToken") or 0)
            page = self.ids[start : start + kwargs["maxResults"]]
            response: Dict[str, Any] = {
                "items": [{"contentDetails": {"videoId": i}} for i in page],
            }
            if start + len(page) < len(self.ids):
                response["nextPageToken"] = str(start + len(page))
            return _FakeRequest(response)
        ids = kwargs["id"].split(",")
        self.videos_list_calls.append(len(ids))
        return _FakeRequest(
            {
                "items": [
                    {
                        "id": i,
                        "snippet": {
                            "title": i,
                            "publishedAt": "2026-12-01T10:00:00Z",
                        },
                        "statistics": {"likeCount": "0"},
                    }
                    for i in ids
                ],
            },
        )


def test_youtube_lists_all_pages_in_batches_of_50() -> None:
    fake = _FakeYouTube()
    uploader = YouTubeUploader.__new__(YouTubeUploader)  # skip OAuth setup
    uploader.youtube_service = fake

    videos = uploader.list_playlist_videos(PLAYLIST)

    assert [v.video_id for v in videos] == fake.ids
    assert fake.videos_list_calls == [50, 50, 20]
    assert videos[0].like_count == 0
    assert videos[0].published_at == datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
