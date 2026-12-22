package app.sayuncheese.android.owner

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import app.sayuncheese.android.BuildConfig
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import okhttp3.HttpUrl.Companion.toHttpUrl

// Keep the bearer out of generated toString, saved state and preferences.
internal class OwnerToken(val origin: String, val value: String) {
    init { require(value.isNotEmpty() && value.all { it in '!'..'~' }) }
}

private fun deviceKey(alias: String): SecretKey {
    val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
    (store.getKey(alias, null) as? SecretKey)?.let { return it }
    val purposes = KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
    val spec = KeyGenParameterSpec.Builder(alias, purposes)
        .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
        .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
        .setKeySize(256)
        .build()
    return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, store.provider).run {
        init(spec)
        generateKey()
    }
}

internal class OwnerStore(
    private val file: File,
    private val origin: String,
    private val key: () -> SecretKey,
) {
    constructor(context: Context) : this(
        File(context.noBackupFilesDir, OwnerStore::class.java.name),
        BuildConfig.API_BASE_URL.toHttpUrl().toString(),
        { deviceKey(OwnerStore::class.java.name) },
    )

    // The device key cannot be exported. Bind the ciphertext to this build's API origin.
    private fun cipher() = Cipher.getInstance("AES/GCM/NoPadding")

    fun save(text: String): Boolean = runCatching {
        val token = OwnerToken(origin, text)
        val cipher = cipher().apply {
            init(Cipher.ENCRYPT_MODE, key())
            updateAAD(origin.toByteArray())
        }
        require(cipher.iv.size == 12)
        val encrypted = cipher.iv + cipher.doFinal(token.value.toByteArray())
        val temp = File.createTempFile(file.name, null, file.parentFile)
        try {
            temp.writeBytes(encrypted)
            Files.move(temp.toPath(), file.toPath(), StandardCopyOption.ATOMIC_MOVE)
        } finally {
            temp.delete()
        }
        read()?.value == text
    }.getOrDefault(false)

    fun read(): OwnerToken? = runCatching {
        val bytes = file.readBytes()
        val cipher = cipher().apply {
            init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, bytes, 0, 12))
            updateAAD(origin.toByteArray())
        }
        OwnerToken(origin, cipher.doFinal(bytes, 12, bytes.size - 12).decodeToString())
    }.getOrNull()

    fun forget() = file.delete() || !file.exists()
}
