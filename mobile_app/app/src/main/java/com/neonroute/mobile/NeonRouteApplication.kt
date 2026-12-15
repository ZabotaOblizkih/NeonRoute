package com.neonroute.mobile

import android.app.Application
import android.net.Uri
import coil3.ImageLoader
import coil3.PlatformContext
import coil3.SingletonImageLoader
import coil3.disk.DiskCache
import coil3.key.Keyer
import coil3.memory.MemoryCache
import coil3.network.okhttp.OkHttpNetworkFetcherFactory
import coil3.request.Options
import com.neonroute.mobile.data.ConnectionStore
import com.neonroute.mobile.data.NeonRouteApi
import okhttp3.OkHttpClient
import okio.Path.Companion.toOkioPath
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class NeonRouteApplication : Application(), SingletonImageLoader.Factory {
    val connectionStore: ConnectionStore by lazy { ConnectionStore(this) }

    private val authImageHttpClient: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .addInterceptor(NeonRouteApi.buildAuthInterceptor(connectionStore))
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(180, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .build()
    }

    override fun newImageLoader(context: PlatformContext): ImageLoader {
        val cacheDir = context.cacheDir.resolve("coil_image_cache")
        return ImageLoader.Builder(context)
            .memoryCache {
                MemoryCache.Builder()
                    .maxSizePercent(context, 0.25)
                    .build()
            }
            .diskCache {
                DiskCache.Builder()
                    .directory(cacheDir.toOkioPath())
                    .maxSizeBytes(256L * 1024 * 1024)
                    .build()
            }
            .components {
                add(
                    Keyer<String> { data, _: Options ->
                        if (data.contains("/media/")) stableMediaCacheKey(data) else null
                    }
                )
                add(OkHttpNetworkFetcherFactory(callFactory = { authImageHttpClient }))
            }
            .build()
    }

    private fun stableMediaCacheKey(rawUrl: String): String {
        val trimmed = rawUrl.trim()
        val parsed = runCatching { Uri.parse(trimmed) }.getOrNull() ?: return trimmed
        val path = parsed.encodedPath?.takeIf { it.isNotBlank() } ?: return trimmed
        if (!path.startsWith("/media/")) return trimmed
        val keptParams = parsed.queryParameterNames
            .filter { it != "token" }
            .sorted()
            .mapNotNull { key ->
                parsed.getQueryParameter(key)?.let { value ->
                    "${URLEncoder.encode(key, "UTF-8")}=${URLEncoder.encode(value, "UTF-8")}"
                }
            }
        return if (keptParams.isEmpty()) path else "$path?${keptParams.joinToString("&")}"
    }
}
