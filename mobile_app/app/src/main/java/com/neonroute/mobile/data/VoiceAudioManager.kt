package com.neonroute.mobile.data

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import androidx.media3.common.MediaItem
import androidx.media3.exoplayer.ExoPlayer
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.concurrent.thread

class VoiceAudioManager(context: Context) {
    private val appContext = context.applicationContext
    private var player: ExoPlayer? = null

    @Volatile
    private var isRecording = false
    private var recordThread: Thread? = null
    private var pcmBuffer: ByteArrayOutputStream? = null

    @SuppressLint("MissingPermission")
    fun startRecording(): Boolean {
        if (isRecording) return false
        val sampleRate = 16000
        val minBuf = AudioRecord.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBuf <= 0) return false

        val recorder = AudioRecord(
            MediaRecorder.AudioSource.MIC,
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            minBuf * 2,
        )
        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            return false
        }

        val out = ByteArrayOutputStream()
        pcmBuffer = out
        isRecording = true
        recorder.startRecording()

        recordThread = thread(start = true, isDaemon = true, name = "NeonRouteMic") {
            val chunk = ByteArray(minBuf)
            try {
                while (isRecording) {
                    val read = recorder.read(chunk, 0, chunk.size)
                    if (read > 0) {
                        synchronized(out) {
                            out.write(chunk, 0, read)
                        }
                    }
                }
            } finally {
                try {
                    recorder.stop()
                } catch (_: Exception) {
                }
                recorder.release()
            }
        }
        return true
    }

    fun stopRecordingWav(): ByteArray {
        isRecording = false
        recordThread?.join(1000)
        recordThread = null
        val pcm = pcmBuffer?.let {
            synchronized(it) { it.toByteArray() }
        } ?: ByteArray(0)
        pcmBuffer = null
        return wrapPcmAsWav(pcm, sampleRate = 16000, channels = 1, bitsPerSample = 16)
    }

    fun playUrl(url: String) {
        val exo = player ?: ExoPlayer.Builder(appContext).build().also { player = it }
        exo.setMediaItem(MediaItem.fromUri(url))
        exo.prepare()
        exo.play()
    }

    fun stopPlayback() {
        player?.stop()
    }

    fun release() {
        isRecording = false
        recordThread?.join(500)
        player?.release()
        player = null
    }

    private fun wrapPcmAsWav(
        pcmData: ByteArray,
        sampleRate: Int,
        channels: Int,
        bitsPerSample: Int,
    ): ByteArray {
        val byteRate = sampleRate * channels * bitsPerSample / 8
        val blockAlign = channels * bitsPerSample / 8
        val header = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
        header.put("RIFF".toByteArray(Charsets.US_ASCII))
        header.putInt(36 + pcmData.size)
        header.put("WAVE".toByteArray(Charsets.US_ASCII))
        header.put("fmt ".toByteArray(Charsets.US_ASCII))
        header.putInt(16)
        header.putShort(1)
        header.putShort(channels.toShort())
        header.putInt(sampleRate)
        header.putInt(byteRate)
        header.putShort(blockAlign.toShort())
        header.putShort(bitsPerSample.toShort())
        header.put("data".toByteArray(Charsets.US_ASCII))
        header.putInt(pcmData.size)
        return header.array() + pcmData
    }
}
