/* Local target regression. Run in an isolated writable directory. */
#include <stdio.h>
#include <string.h>
#include <zlib.h>
#ifdef CHECK_CONSUMERS
#include <png.h>
#include <archive.h>
#include <archive_entry.h>
#include <curl/curl.h>
#if PNG_ZLIB_VERNUM != ZLIB_VERNUM
#error mismatched PNG provider
#endif
#endif

#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "failed line %d: %s\n", __LINE__, #expr); return 1; } } while (0)
static unsigned char raw[131072], encoded[140000], decoded[sizeof raw];

#ifdef CHECK_CONSUMERS
static size_t received;
static size_t sink(char *p, size_t size, size_t count, void *unused) {
    size_t n = size * count;
    if (n > sizeof decoded - received) return 0;
    memcpy(decoded + received, p, n);
    received += n;
    return n;
}
#endif

int main(int argc, char **argv) {
    const unsigned char known[] = "123456789";
    CHECK(!strcmp(zlibVersion(), ZLIB_VERSION));
    CHECK(crc32(0, known, 9) == 0xcbf43926UL);
    CHECK(adler32(1, known, 9) == 0x091e01deUL);
    for (size_t i = 0; i < sizeof raw; i++) raw[i] = (unsigned char)(i * 17 + i / 113);
    uLongf len = sizeof encoded, n = sizeof decoded;
    CHECK(compress(encoded, &len, raw, sizeof raw) == Z_OK);
    CHECK(uncompress(decoded, &n, encoded, len) == Z_OK && n == sizeof raw && !memcmp(raw, decoded, n));
    gzFile gz = gzopen("local-fixture.gz", "wb");
    CHECK(gz && gzwrite(gz, raw, sizeof raw) == sizeof raw && gzclose(gz) == Z_OK);
    memset(decoded, 0, sizeof decoded);
    gz = gzopen("local-fixture.gz", "rb");
    CHECK(gz && gzread(gz, decoded, sizeof decoded) == sizeof raw && gzclose(gz) == Z_OK);
    CHECK(!memcmp(raw, decoded, sizeof raw));
    printf("zlib-ng %s compat %s vernum %#x roundtrip CRC Adler gzip OK\n",
           ZLIBNG_VERSION, zlibVersion(), ZLIB_VERNUM);
#ifdef CHECK_CONSUMERS
    png_image img = {0};
    img.version = PNG_IMAGE_VERSION;
    img.width = 256; img.height = 128; img.format = PNG_FORMAT_RGBA;
    png_alloc_size_t size = sizeof encoded;
    CHECK(png_image_write_to_memory(&img, encoded, &size, 0, raw, 0, NULL));
    CHECK(png_image_begin_read_from_memory(&img, encoded, size));
    img.format = PNG_FORMAT_RGBA;
    memset(decoded, 0, sizeof decoded);
    CHECK(PNG_IMAGE_SIZE(img) == sizeof decoded && png_image_finish_read(&img, NULL, decoded, 0, NULL));
    CHECK(!memcmp(raw, decoded, sizeof raw));
    png_image_free(&img);
    puts("PNG OK");
    struct archive *a = archive_write_new();
    struct archive_entry *e = archive_entry_new();
    size_t used = 0;
    CHECK(a && e && archive_write_set_format_zip(a) == ARCHIVE_OK);
    CHECK(archive_write_zip_set_compression_deflate(a) == ARCHIVE_OK);
    CHECK(archive_write_open_memory(a, encoded, sizeof encoded, &used) == ARCHIVE_OK);
    archive_entry_set_pathname(e, "fixture.bin");
    archive_entry_set_size(e, sizeof raw);
    archive_entry_set_filetype(e, AE_IFREG);
    archive_entry_set_perm(e, 0644);
    CHECK(archive_write_header(a, e) == ARCHIVE_OK);
    CHECK(archive_write_data(a, raw, sizeof raw) == sizeof raw);
    archive_entry_free(e);
    CHECK(archive_write_close(a) == ARCHIVE_OK && archive_write_free(a) == ARCHIVE_OK);
    CHECK(encoded[8] == 8 && encoded[9] == 0);
    a = archive_read_new();
    CHECK(archive_read_support_format_zip(a) == ARCHIVE_OK);
    CHECK(archive_read_open_memory(a, encoded, used) == ARCHIVE_OK);
    CHECK(archive_read_next_header(a, &e) == ARCHIVE_OK);
    memset(decoded, 0, sizeof decoded);
    CHECK(archive_read_data(a, decoded, sizeof decoded) == sizeof raw);
    CHECK(!memcmp(raw, decoded, sizeof raw) && archive_read_free(a) == ARCHIVE_OK);
    puts("ZIP deflate OK");
    CHECK(argc == 2 && !strncmp(argv[1], "http://127.0.0.1:", 17));
    CHECK(curl_global_init(CURL_GLOBAL_DEFAULT) == CURLE_OK);
    const curl_version_info_data *v = curl_version_info(CURLVERSION_NOW);
    CHECK(v->libz_version && !strcmp(v->libz_version, ZLIB_VERSION));
    CURL *h = curl_easy_init();
    CHECK(h);
    memset(decoded, 0, sizeof decoded);
    curl_easy_setopt(h, CURLOPT_URL, argv[1]);
    curl_easy_setopt(h, CURLOPT_PROXY, "");
    curl_easy_setopt(h, CURLOPT_TIMEOUT, 10L);
    curl_easy_setopt(h, CURLOPT_ACCEPT_ENCODING, "gzip");
    curl_easy_setopt(h, CURLOPT_WRITEFUNCTION, sink);
    char error[CURL_ERROR_SIZE] = {0};
    curl_easy_setopt(h, CURLOPT_ERRORBUFFER, error);
    CURLcode status = curl_easy_perform(h);
    if (status != CURLE_OK || received != sizeof raw)
        fprintf(stderr, "curl %d: %s (%zu bytes)\n", status, error, received);
    CHECK(status == CURLE_OK && received == sizeof raw);
    CHECK(!memcmp(raw, decoded, sizeof raw));
    curl_easy_cleanup(h);
    curl_global_cleanup();
    puts("curl gzip OK");
#endif
    return 0;
}
