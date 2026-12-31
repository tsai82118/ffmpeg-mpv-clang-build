/* Link against the staged Windows import library and exercise the exported ABI. */
#include <mpv/client.h>
#include <stdio.h>

int main(void)
{
    unsigned long version = mpv_client_api_version();
    if (version != MPV_CLIENT_API_VERSION)
        return 1;
    mpv_handle *mpv = mpv_create();
    if (!mpv)
        return 2;
    int failed = mpv_set_option_string(mpv, "config", "no") < 0 ||
                 mpv_set_option_string(mpv, "vo", "null") < 0 ||
                 mpv_set_option_string(mpv, "ao", "null") < 0 ||
                 mpv_initialize(mpv) < 0;
    mpv_terminate_destroy(mpv);
    if (failed)
        return 3;
    printf("libmpv API %lu.%lu OK\n", version >> 16, version & 65535);
    return 0;
}
