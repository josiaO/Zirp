package com.zirp.kiosk.help

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.util.Log
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.UseCase
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.NotFoundException
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.zirp.kiosk.TAG
import kotlinx.coroutines.suspendCancellableCoroutine
import java.io.ByteArrayOutputStream
import java.util.concurrent.Executors
import kotlin.coroutines.resume

/**
 * The kiosk's own camera, for two jobs that never run together:
 * reading a ticket's QR on the start screen (when setup chose the camera as
 * scanner), and taking the photo sent with a help call.
 */
class KioskCamera(private val context: Context, private val owner: LifecycleOwner) {
    private val analysis = Executors.newSingleThreadExecutor()
    private var provider: ProcessCameraProvider? = null
    private var capture: ImageCapture? = null
    /** What this object bound: another screen's camera is not touched when this one stops. */
    private var bound: Array<UseCase> = emptyArray()
    /** Counts starts and stops, so a camera that gets ready after it was stopped stays off. */
    private var turn = 0
    private var lastCode = ""
    private var lastCodeAt = 0L

    val allowed: Boolean
        get() = ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    val present: Boolean
        get() = context.packageManager.hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY)

    private fun withProvider(block: (ProcessCameraProvider) -> Unit) {
        provider?.let { return block(it) }
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            val p = runCatching { future.get() }.getOrElse { Log.w(TAG, "no camera provider", it); return@addListener }
            provider = p
            block(p)
        }, ContextCompat.getMainExecutor(context))
    }

    private fun selector(p: ProcessCameraProvider, facing: String): CameraSelector? {
        val wanted = if (facing == "back") CameraSelector.DEFAULT_BACK_CAMERA else CameraSelector.DEFAULT_FRONT_CAMERA
        val other = if (facing == "back") CameraSelector.DEFAULT_FRONT_CAMERA else CameraSelector.DEFAULT_BACK_CAMERA
        return listOf(wanted, other).firstOrNull { runCatching { p.hasCamera(it) }.getOrDefault(false) }
    }

    /** Shows the camera in [view] and reports each QR it reads (the same code at most every 4 s). */
    fun startScanner(view: PreviewView, facing: String, onCode: (String) -> Unit) {
        if (!allowed || !present) return
        val mine = ++turn
        withProvider { p ->
            if (mine != turn) return@withProvider
            val camera = selector(p, facing) ?: return@withProvider
            val preview = Preview.Builder().build().also { it.setSurfaceProvider(view.surfaceProvider) }
            val reader = MultiFormatReader().apply {
                setHints(mapOf(DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.QR_CODE), DecodeHintType.TRY_HARDER to true))
            }
            val analyzer = ImageAnalysis.Builder()
                .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                .build()
                .also { it.setAnalyzer(analysis) { image -> decode(reader, image)?.let { code -> deliver(code, onCode) } } }
            try {
                p.unbindAll()
                capture = null
                p.bindToLifecycle(owner, camera, preview, analyzer)
                bound = arrayOf(preview, analyzer)
            } catch (e: Exception) {
                Log.w(TAG, "camera scanner not started", e)
            }
        }
    }

    /** Shows the camera in [view], ready for [takeJpeg]. */
    fun startPhoto(view: PreviewView, facing: String) {
        if (!allowed || !present) return
        val mine = ++turn
        withProvider { p ->
            if (mine != turn) return@withProvider
            val camera = selector(p, facing) ?: return@withProvider
            val preview = Preview.Builder().build().also { it.setSurfaceProvider(view.surfaceProvider) }
            val shot = ImageCapture.Builder().setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY).build()
            try {
                p.unbindAll()
                p.bindToLifecycle(owner, camera, preview, shot)
                bound = arrayOf(preview, shot)
                capture = shot
            } catch (e: Exception) {
                Log.w(TAG, "camera not started", e)
                capture = null
            }
        }
    }

    /** A JPEG no larger than 960 px on its long side, or null (no camera, not allowed, failed). */
    suspend fun takeJpeg(): ByteArray? {
        val shot = capture ?: return null
        return suspendCancellableCoroutine { cont ->
            shot.takePicture(analysis, object : ImageCapture.OnImageCapturedCallback() {
                override fun onCaptureSuccess(image: ImageProxy) {
                    val bytes = try {
                        shrink(image)
                    } catch (e: Exception) {
                        Log.w(TAG, "help photo not encoded", e)
                        null
                    } finally {
                        image.close()
                    }
                    if (cont.isActive) cont.resume(bytes)
                }

                override fun onError(exception: ImageCaptureException) {
                    Log.w(TAG, "help photo failed", exception)
                    if (cont.isActive) cont.resume(null)
                }
            })
        }
    }

    fun stop() {
        capture = null
        turn++
        runCatching { provider?.unbind(*bound) }
        bound = emptyArray()
    }

    fun release() {
        stop()
        analysis.shutdown()
    }

    private fun deliver(code: String, onCode: (String) -> Unit) {
        val now = System.currentTimeMillis()
        if (code == lastCode && now - lastCodeAt < 4000) return
        lastCode = code
        lastCodeAt = now
        ContextCompat.getMainExecutor(context).execute { onCode(code) }
    }

    private fun decode(reader: MultiFormatReader, image: ImageProxy): String? {
        try {
            val plane = image.planes[0]
            val buffer = plane.buffer
            val data = ByteArray(buffer.remaining()).also { buffer.get(it) }
            val source = PlanarYUVLuminanceSource(data, plane.rowStride, image.height, 0, 0, image.width, image.height, false)
            return try {
                reader.decodeWithState(BinaryBitmap(HybridBinarizer(source))).text
            } catch (e: NotFoundException) {
                // Light text on dark: try the inverted picture too.
                runCatching { reader.decodeWithState(BinaryBitmap(HybridBinarizer(source.invert()))).text }.getOrNull()
            } finally {
                reader.reset()
            }
        } catch (e: Exception) {
            return null
        } finally {
            image.close()
        }
    }

    private fun shrink(image: ImageProxy): ByteArray {
        val buffer = image.planes[0].buffer
        val jpeg = ByteArray(buffer.remaining()).also { buffer.get(it) }
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, bounds)
        var sample = 1
        while (maxOf(bounds.outWidth, bounds.outHeight) / (sample * 2) >= 960) sample *= 2
        var bitmap = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, BitmapFactory.Options().apply { inSampleSize = sample })
        val rotation = image.imageInfo.rotationDegrees
        if (rotation != 0) {
            val turned = Bitmap.createBitmap(bitmap, 0, 0, bitmap.width, bitmap.height, Matrix().apply { postRotate(rotation.toFloat()) }, true)
            if (turned !== bitmap) bitmap.recycle()
            bitmap = turned
        }
        return ByteArrayOutputStream().use { out ->
            bitmap.compress(Bitmap.CompressFormat.JPEG, 75, out)
            bitmap.recycle()
            out.toByteArray()
        }
    }
}
