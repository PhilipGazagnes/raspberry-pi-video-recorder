"""
Upload Controller

High-level coordinator for video uploads.
Simplifies upload operations for the main service.

This follows the same pattern as hardware/controllers/led_controller.py
- Clean, simple API for main service
- Handles all upload complexity internally
- Proper error handling and logging
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from config.settings import (
    VIDEO_TITLE_PART_FORMAT,
    YOUTUBE_CLEANUP_AFTER_DAYS,
    YOUTUBE_CLEANUP_DRY_RUN,
    YOUTUBE_CLEANUP_MAX_DELETES,
)
from upload.constants import VIDEO_TITLE_PREFIX, UploadStatus
from upload.factory import create_uploader
from upload.interfaces.uploader_interface import (
    UploaderError,
    UploaderInterface,
    UploadResult,
)


class UploadController:
    """
    High-level video upload controller.

    This class:
    - Provides simple upload API for main service
    - Formats video metadata (title, timestamp)
    - Handles uploader initialization
    - Provides connection testing

    Usage:
        controller = UploadController()

        # Upload video
        result = controller.upload_video(
            video_path="/path/to/video.mp4",
            timestamp="2025-10-12 18:30:45"
        )

        if result.success:
            print(f"Uploaded: {result.video_id}")
    """

    def __init__(
        self,
        uploader: Optional[UploaderInterface] = None,
        playlist_id: Optional[str] = None,
    ):
        """
        Initialize upload controller.

        Args:
            uploader: UploaderInterface implementation, or None to auto-create
            playlist_id: Default playlist for uploads (can be overridden per upload)

        Example:
            # Normal usage - auto-creates from .env
            controller = UploadController()

            # Custom uploader (testing)
            mock = MockUploader()
            controller = UploadController(uploader=mock)
        """
        self.logger = logging.getLogger(__name__)

        # Create or use provided uploader
        # Pass playlist_id to factory so it reaches YouTubeUploader
        self.uploader = uploader or create_uploader(playlist_id=playlist_id)
        self.default_playlist_id = playlist_id

        # Verify uploader is ready
        if not self.uploader.is_available():
            self.logger.warning(
                "Uploader initialized but not available. "
                "Check authentication and network connection.",
            )

        self.logger.info("Upload Controller initialized")

    def upload_video(
        self,
        video_path: str,
        timestamp: str,
        playlist_id: Optional[str] = None,
        part: Optional[int] = None,
    ) -> UploadResult:
        """
        Upload video with automatic metadata formatting.

        This is the main method for the service to call.
        Handles all formatting and delegates to uploader.

        Args:
            video_path: Path to video file
            timestamp: Recording timestamp (format: "YYYY-MM-DD HH:MM:SS")
            playlist_id: Override default playlist (optional)
            part: Chunk number within the session, added to the title
                (None for a video that is not a chunk)

        Returns:
            UploadResult with success status and details

        Example:
            result = controller.upload_video(
                video_path="/recordings/2025-10-12_18-30-45.mp4",
                timestamp="2025-10-12 18:30:45"
            )

            if result.success:
                storage.mark_uploaded(video_path, result.video_id)
            else:
                logger.error(f"Upload failed: {result.error_message}")
        """
        # Format video title
        title = self._format_video_title(timestamp)
        if part is not None:
            title += VIDEO_TITLE_PART_FORMAT.format(part=part)

        # Determine playlist
        target_playlist = playlist_id or self.default_playlist_id

        self.logger.info(f"Uploading video: {video_path}")
        self.logger.debug(f"Title: {title}, Playlist: {target_playlist}")

        # Delegate to uploader
        result = self.uploader.upload_video(
            video_path=video_path,
            title=title,
            description="",  # No description as per requirements
            tags=None,  # Use default tags from constants
            playlist_id=target_playlist,
        )

        # Log result
        if result.success:
            self.logger.info(
                f"✅ Upload successful: {result.video_id} "
                f"({result.upload_duration:.1f}s, "
                f"{result.file_size / (1024 * 1024):.1f} MB)",
            )
        else:
            self.logger.error(
                f"❌ Upload failed: {result.error_message} "
                f"(status: {result.status.value})",
            )

        return result

    def _format_video_title(self, timestamp: str) -> str:
        """
        Format video title from timestamp in French format.

        Args:
            timestamp: Timestamp string (format: "YYYY-MM-DD HH:MM:SS")

        Returns:
            Formatted title: "Lundi 10/02/2026 - 19:46"

        Example:
            _format_video_title("2026-02-10 19:46:30")
            # Returns: "Lundi 10/02/2026 - 19:46"
        """
        # French day names (Monday=0, Sunday=6)
        french_days = {
            0: "Lundi",
            1: "Mardi",
            2: "Mercredi",
            3: "Jeudi",
            4: "Vendredi",
            5: "Samedi",
            6: "Dimanche",
        }

        try:
            # Parse timestamp
            dt = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S")

            # Get French day name
            day_name = french_days[dt.weekday()]

            # Format as: Lundi 10/02/2026 - 19:46
            formatted = f"{day_name} {dt.strftime('%d/%m/%Y - %H:%M')}"

            return formatted

        except (ValueError, KeyError) as e:
            # Invalid format - use fallback with warning
            self.logger.warning(
                f"Invalid timestamp format: {timestamp}. "
                f"Expected: YYYY-MM-DD HH:MM:SS. Error: {e}",
            )
            return f"{VIDEO_TITLE_PREFIX} {timestamp}"

    def cleanup_unliked_videos(
        self,
        after_days: int = YOUTUBE_CLEANUP_AFTER_DAYS,
        dry_run: bool = YOUTUBE_CLEANUP_DRY_RUN,
        now: Optional[datetime] = None,
        max_deletes: int = YOUTUBE_CLEANUP_MAX_DELETES,
    ) -> Optional[List[str]]:
        """
        Delete playlist videos older than after_days that have no like.

        Covers the WHOLE default playlist, videos added by hand included.
        A video with at least one like, or whose likes are hidden, is kept.

        Args:
            after_days: Minimum age (days since publishing) to delete
            dry_run: Only log what would be deleted
            now: Current time, for tests (default: now, UTC)
            max_deletes: Most deletions in one run (oldest first); the rest
                waits for the next run

        Returns:
            Ids deleted (in dry run: ids that would be deleted), an empty
            list if no playlist is set, or None if the playlist could not
            be read (try again later). All errors are caught and logged.
        """
        if not self.default_playlist_id:
            self.logger.debug("YouTube cleanup skipped: no playlist set")
            return []
        now = now or datetime.now(timezone.utc)
        try:
            videos = self.uploader.list_playlist_videos(self.default_playlist_id)
        except Exception as e:
            self.logger.error(f"YouTube cleanup: cannot list playlist: {e}")
            return None

        too_old = now - timedelta(days=after_days)
        expired = [v for v in videos if v.like_count == 0 and v.published_at < too_old]
        self.logger.info(
            f"YouTube cleanup: {len(expired)} of {len(videos)} playlist "
            f"video(s) are older than {after_days} days with no like"
            f"{' (dry run, nothing deleted)' if dry_run else ''}",
        )
        expired.sort(key=lambda v: v.published_at)  # oldest first
        deleted: List[str] = []
        for video in expired[:max_deletes]:
            age_days = (now - video.published_at).days
            label = f"{video.video_id} '{video.title}' ({age_days} days old)"
            if dry_run:
                self.logger.info(f"YouTube cleanup (dry run): would delete {label}")
                deleted.append(video.video_id)
                continue
            try:
                self.uploader.delete_video(video.video_id)
            except UploaderError as e:
                self.logger.error(f"YouTube cleanup: failed to delete {label}: {e}")
                # WHY stop: out of quota or not allowed (e.g. a video added
                #   by hand from another account) - the next ones would fail
                #   too, and each failed call still costs quota
                if e.status in (UploadStatus.QUOTA_EXCEEDED, UploadStatus.AUTH_ERROR):
                    break
                continue
            except Exception as e:
                self.logger.error(f"YouTube cleanup: failed to delete {label}: {e}")
                continue
            self.logger.warning(f"YouTube cleanup: deleted {label}")
            deleted.append(video.video_id)
        return deleted

    def test_connection(self) -> bool:
        """
        Test connection to YouTube API.

        Use this before uploading to verify system is ready.

        Returns:
            True if connection successful

        Example:
            if not controller.test_connection():
                print("Cannot connect to YouTube. Check network and auth.")
        """
        self.logger.info("Testing YouTube connection...")

        try:
            result = self.uploader.test_connection()

            if result:
                self.logger.info("✅ Connection test passed")
            else:
                self.logger.warning("❌ Connection test failed")

            return result

        except Exception as e:
            self.logger.error(f"Connection test error: {e}")
            return False

    def is_ready(self) -> bool:
        """
        Check if uploader is ready to upload.

        Returns:
            True if authenticated and ready

        Example:
            if controller.is_ready():
                result = controller.upload_video(...)
        """
        return self.uploader.is_available()

    def get_status(self) -> Dict[str, Any]:
        """
        Get current controller status.

        Returns:
            Dictionary with status information

        Example:
            status = controller.get_status()
            print(f"Ready: {status['ready']}")
            print(f"Playlist: {status['playlist_id']}")
        """
        return {
            "ready": self.is_ready(),
            "playlist_id": self.default_playlist_id,
            "uploader_type": type(self.uploader).__name__,
        }

    def set_default_playlist(self, playlist_id: str) -> None:
        """
        Change default playlist for future uploads.

        Args:
            playlist_id: YouTube playlist ID

        Example:
            controller.set_default_playlist("PLxxxxxxxxxx")
        """
        self.default_playlist_id = playlist_id
        self.logger.info(f"Default playlist set to: {playlist_id}")

    def cleanup(self) -> None:
        """
        Clean up resources.

        Currently no cleanup needed, but provided for consistency
        with hardware module pattern.
        """
        self.logger.info("Upload Controller cleanup")
