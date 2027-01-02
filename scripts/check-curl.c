/* Offline check against the same static archive used by the target programs. */
#include <curl/curl.h>
#include <zlib.h>
#ifndef ZLIBNG_VERSION
#error expected zlib-ng compatibility header
#endif
#include <stdio.h>
#include <string.h>

int main(void)
{
    if (curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK)
        return 1;
    const curl_version_info_data *v = curl_version_info(CURLVERSION_NOW);
    const int required = CURL_VERSION_SSL | CURL_VERSION_HTTP2 | CURL_VERSION_HTTP3 |
        CURL_VERSION_BROTLI | CURL_VERSION_ZSTD | CURL_VERSION_LIBZ |
        CURL_VERSION_PSL | CURL_VERSION_IDN | CURL_VERSION_SSPI;
    int http = 0, https = 0;
    puts(curl_version());
    for (const char *const *p = v->protocols; *p; ++p) {
        printf("%s ", *p);
        http |= !strcmp(*p, "http");
        https |= !strcmp(*p, "https");
    }
    puts("");
    int ok = http && https && (v->features & required) == required &&
        v->libz_version && !strcmp(v->libz_version, ZLIB_VERSION) &&
        v->ssl_version && !strncmp(v->ssl_version, "OpenSSL/", 8);
    curl_global_cleanup();
    return ok ? 0 : 1;
}
