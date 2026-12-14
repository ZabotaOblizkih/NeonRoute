package com.neonroute.mobile.data

import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import androidx.core.content.FileProvider
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.IOException

object ImageActions {
    private suspend fun fetchBytes(httpClient: OkHttpClient, url: String): Pair<ByteArray, String> =
        withContext(Dispatchers.IO) {
            if (url.startsWith("file://") || url.startsWith("/")) {
                val path = if (url.startsWith("file://")) Uri.parse(url).path.orEmpty() else url
                val f = File(path)
                if (!f.isFile) throw IOException("Файл изображения не найден")
                val ext = f.extension.lowercase()
                val mime = when (ext) {
                    "jpg", "jpeg" -> "image/jpeg"
                    "webp" -> "image/webp"
                    else -> "image/png"
                }
                return@withContext f.readBytes() to mime
            }
            val req = Request.Builder().url(url).get().build()
            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("HTTP ${resp.code}")
                val bytes = resp.body?.bytes() ?: throw IOException("Empty body")
                val mime = resp.header("Content-Type")?.substringBefore(';')?.trim()
                    ?.takeIf { it.startsWith("image/") } ?: "image/png"
                bytes to mime
            }
        }

    suspend fun downloadToGallery(
        context: Context,
        httpClient: OkHttpClient,
        url: String,
    ): String {
        val (bytes, mime) = fetchBytes(httpClient, url)
        val ext = when {
            mime.contains("jpeg") || mime.contains("jpg") -> "jpg"
            mime.contains("webp") -> "webp"
            else -> "png"
        }
        val filename = "NeonRoute_${System.currentTimeMillis()}.$ext"
        withContext(Dispatchers.IO) {
            val resolver = context.contentResolver
            val values = ContentValues().apply {
                put(MediaStore.Images.Media.DISPLAY_NAME, filename)
                put(MediaStore.Images.Media.MIME_TYPE, mime)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    put(MediaStore.Images.Media.RELATIVE_PATH, "${Environment.DIRECTORY_PICTURES}/NeonRoute")
                    put(MediaStore.Images.Media.IS_PENDING, 1)
                }
            }
            val uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
                ?: throw IOException("Не удалось создать запись MediaStore")
            resolver.openOutputStream(uri)?.use { it.write(bytes) }
                ?: throw IOException("Не удалось записать файл")
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                values.clear()
                values.put(MediaStore.Images.Media.IS_PENDING, 0)
                resolver.update(uri, values, null, null)
            }
        }
        return filename
    }

    suspend fun shareImage(
        context: Context,
        httpClient: OkHttpClient,
        url: String,
    ) {
        val (bytes, mime) = fetchBytes(httpClient, url)
        val ext = when {
            mime.contains("jpeg") || mime.contains("jpg") -> "jpg"
            mime.contains("webp") -> "webp"
            else -> "png"
        }
        val file = withContext(Dispatchers.IO) {
            val dir = File(context.cacheDir, "shared_images").apply { mkdirs() }
            File(dir, "share_${System.currentTimeMillis()}.$ext").apply { writeBytes(bytes) }
        }
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
        val intent = Intent(Intent.ACTION_SEND).apply {
            type = mime
            putExtra(Intent.EXTRA_STREAM, uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        context.startActivity(Intent.createChooser(intent, "Поделиться изображением"))
    }
}
