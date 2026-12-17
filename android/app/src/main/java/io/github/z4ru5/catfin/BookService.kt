package io.github.z4ru5.catfin

import android.app.PendingIntent
import android.content.Intent
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.CommandButton
import androidx.media3.session.DefaultMediaNotificationProvider
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture

/** Keeps the book playing with the app closed or the screen off, and is the lock screen's and the headphones' way in. */
@androidx.annotation.OptIn(UnstableApi::class)
class BookService : MediaSessionService() {
    private var session: MediaSession? = null

    override fun onCreate() {
        super.onCreate()
        setMediaNotificationProvider(DefaultMediaNotificationProvider.Builder(this).build().apply { setSmallIcon(R.drawable.ic_notify) })
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java).putExtra("go", "listen"), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        session = MediaSession.Builder(this, ChapterPlayer(BookPlayer.exo))
            .setSessionActivity(open)
            .setMediaButtonPreferences(buttons())
            .setCallback(object : MediaSession.Callback {
                // a headphone button after the app was closed: the last book, where it was
                override fun onPlaybackResumption(s: MediaSession, c: MediaSession.ControllerInfo, isForPlayback: Boolean): ListenableFuture<MediaSession.MediaItemsWithStartPosition> {
                    if (!BookPlayer.reopen()) return Futures.immediateFailedFuture(UnsupportedOperationException("no book"))
                    return Futures.immediateFuture(MediaSession.MediaItemsWithStartPosition(listOf(BookPlayer.item(BookPlayer.book!!)), 0, (BookPlayer.position * 1000).toLong()))
                }
            })
            .build()
            .also { addSession(it) }
    }

    private fun buttons(): List<CommandButton> {
        val back = BookPlayer.step("back", 15).toInt()
        val fwd = BookPlayer.step("fwd", 30).toInt()
        return listOf(
            CommandButton.Builder(when (back) { 10 -> CommandButton.ICON_SKIP_BACK_10; 15 -> CommandButton.ICON_SKIP_BACK_15; 30 -> CommandButton.ICON_SKIP_BACK_30; else -> CommandButton.ICON_SKIP_BACK })
                .setDisplayName("Back $back seconds").setPlayerCommand(Player.COMMAND_SEEK_BACK).setSlots(CommandButton.SLOT_BACK).build(),
            CommandButton.Builder(when (fwd) { 10 -> CommandButton.ICON_SKIP_FORWARD_10; 15 -> CommandButton.ICON_SKIP_FORWARD_15; 30 -> CommandButton.ICON_SKIP_FORWARD_30; else -> CommandButton.ICON_SKIP_FORWARD })
                .setDisplayName("Forward $fwd seconds").setPlayerCommand(Player.COMMAND_SEEK_FORWARD).setSlots(CommandButton.SLOT_FORWARD).build(),
        )
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        session?.setMediaButtonPreferences(buttons())  // (the steps may have been changed in Settings)
        return super.onStartCommand(intent, flags, startId)
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo) = session

    override fun onDestroy() {
        session?.release()  // (the player itself belongs to BookPlayer, and stays)
        session = null
        super.onDestroy()
    }
}

/** The book for the outside world: the chapter is the track, and every skip is the small step (a double tap on the
 *  headphones in the dark must not throw you into the next chapter). */
@androidx.annotation.OptIn(UnstableApi::class)
private class ChapterPlayer(player: Player) : ForwardingPlayer(player) {
    private val start get() = BookPlayer.book?.let { (it.starts[BookPlayer.chapter] * 1000).toLong() } ?: 0L
    private val length get() = BookPlayer.book?.let { (it.end(BookPlayer.chapter) * 1000).toLong() - start } ?: super.getDuration()

    override fun getDuration() = length
    override fun getContentDuration() = length
    override fun getCurrentPosition() = (super.getCurrentPosition() - start).coerceIn(0, length.coerceAtLeast(0))
    override fun getContentPosition() = currentPosition
    override fun getBufferedPosition() = (super.getBufferedPosition() - start).coerceIn(0, length.coerceAtLeast(0))
    override fun getContentBufferedPosition() = bufferedPosition

    override fun getAvailableCommands(): Player.Commands = super.getAvailableCommands().buildUpon()
        .addAll(Player.COMMAND_PLAY_PAUSE, Player.COMMAND_SEEK_IN_CURRENT_MEDIA_ITEM, Player.COMMAND_SEEK_BACK, Player.COMMAND_SEEK_FORWARD, Player.COMMAND_SEEK_TO_NEXT, Player.COMMAND_SEEK_TO_PREVIOUS)
        .remove(Player.COMMAND_SET_SPEED_AND_PITCH).build()
    override fun isCommandAvailable(command: Int) = availableCommands.contains(command)

    override fun play() = BookPlayer.start()
    override fun pause() = BookPlayer.pause()
    override fun setPlayWhenReady(playWhenReady: Boolean) = if (playWhenReady) play() else pause()
    override fun seekTo(positionMs: Long) = BookPlayer.seek((start + positionMs) / 1000.0)
    override fun seekTo(mediaItemIndex: Int, positionMs: Long) = seekTo(positionMs)
    override fun seekBack() = BookPlayer.skip(-BookPlayer.step("back", 15))
    override fun seekForward() = BookPlayer.skip(BookPlayer.step("fwd", 30))
    override fun seekToPrevious() = seekBack()
    override fun seekToNext() = seekForward()
    override fun seekToPreviousMediaItem() = seekBack()
    override fun seekToNextMediaItem() = seekForward()
    override fun getSeekBackIncrement() = (BookPlayer.step("back", 15) * 1000).toLong()
    override fun getSeekForwardIncrement() = (BookPlayer.step("fwd", 30) * 1000).toLong()

    // the last book was already opened by BookPlayer.reopen(): what the session hands in is that same one
    override fun setMediaItems(mediaItems: MutableList<MediaItem>, startIndex: Int, startPositionMs: Long) = Unit
    override fun setMediaItems(mediaItems: MutableList<MediaItem>, resetPosition: Boolean) = Unit
    override fun setMediaItem(mediaItem: MediaItem, startPositionMs: Long) = Unit
    override fun stop() = BookPlayer.pause()
}
