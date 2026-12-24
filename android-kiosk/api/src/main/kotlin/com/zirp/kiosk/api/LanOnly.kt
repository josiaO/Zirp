package com.zirp.kiosk.api

import okhttp3.Interceptor
import okhttp3.Response
import java.io.IOException
import java.net.Inet6Address
import java.net.InetAddress

/**
 * Requests without encryption go to private addresses only. As a network interceptor it sees the
 * address really connected to, whatever a name or a setting said, and runs before anything is sent.
 *
 * Android's own network_security_config cannot do this: its domain-config takes names and single
 * addresses, not ranges.
 */
class LanOnly(private val allowed: (InetAddress) -> Boolean = ::isPrivate) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val address = chain.connection()?.route()?.socketAddress?.address
        if (!chain.request().isHttps && (address == null || !allowed(address))) {
            throw IOException("${chain.request().url.host} is not on the site's own network, and the connection is not encrypted: nothing was sent")
        }
        return chain.proceed(chain.request())
    }

    companion object {
        /** 10/8, 172.16/12, 192.168/16, link-local, this device; for IPv6 fc00::/7 and link-local. */
        fun isPrivate(address: InetAddress): Boolean =
            address.isLoopbackAddress || address.isSiteLocalAddress || address.isLinkLocalAddress ||
                (address is Inet6Address && (address.address[0].toInt() and 0xfe) == 0xfc)
    }
}
