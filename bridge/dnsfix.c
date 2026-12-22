/*
 * dnsfix.so — bionic DNS shim for the leapfrog_native chroot.
 *
 * Intercepts getaddrinfo() to rewrite defunct TUTK hostnames to live ones.
 * Loaded with RTLD_GLOBAL before libTUTKGlobalAPIs.so so the override
 * applies to every DNS lookup the SDK makes.
 *
 * ds.iotcplatform.com is NXDOMAIN (decommissioned). Redirect it to m1
 * which is the actual master server list entry point.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <netdb.h>
#include <string.h>
#include <stdio.h>

static int (*real_getaddrinfo)(const char *, const char *,
                               const struct addrinfo *,
                               struct addrinfo **) = NULL;

int getaddrinfo(const char *node, const char *service,
                const struct addrinfo *hints, struct addrinfo **res) {
    if (!real_getaddrinfo)
        real_getaddrinfo = dlsym(RTLD_NEXT, "getaddrinfo");

    const char *resolved_node = node;

    if (node) {
        /* Log all lookups so we can see what the SDK is trying to resolve */
        fprintf(stderr, "[dnsfix] lookup: %s\n", node);

        /* Redirect defunct ds.iotcplatform.com to m1 */
        if (strcmp(node, "ds.iotcplatform.com") == 0) {
            fprintf(stderr, "[dnsfix] redirect -> m1.iotcplatform.com\n");
            resolved_node = "m1.iotcplatform.com";
        }
    }

    int rc = real_getaddrinfo(resolved_node, service, hints, res);
    if (node) fprintf(stderr, "[dnsfix] result for %s: %d\n", node, rc);
    return rc;
}
