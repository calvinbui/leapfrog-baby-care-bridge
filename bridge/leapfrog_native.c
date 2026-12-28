/* LeapFrog Baby Care native bridge (Android arm64).
 *
 * Uses the Baby Care app's TUTK SDK 4.x via dlopen + libsodium for
 * the camera-side X25519 + ChaCha20-Poly1305 handshake.
 *
 * The IOTC connection ABI is the 1.3.1 one (152-byte IotcConnectInput);
 * the bridge requires the 1.3.1 SDK libraries.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

/* Read the first non-comment, nonblank line as a raw key or a recognised
 * assignment. Values may be quoted. The caller frees the returned string. */
static char *load_license_key(const char *path) {
  static const char *const prefixes[] = {
      "LEAPFROG_LICENSE_KEY=", "LICENSE_KEY=", "KEY="};
  FILE *fp = fopen(path, "r");
  if (!fp)
    return NULL;
  char line[4096];
  char *result = NULL;
  while (fgets(line, sizeof(line), fp)) {
    /* Skip leading whitespace, comment lines, blank lines */
    char *p = line;
    while (*p == ' ' || *p == '\t')
      p++;
    if (*p == '#' || *p == '\n' || *p == '\r' || *p == '\0')
      continue;

    /* Strip trailing whitespace */
    size_t n = strlen(p);
    while (n > 0 && (p[n - 1] == '\n' || p[n - 1] == '\r' || p[n - 1] == ' ' ||
                     p[n - 1] == '\t')) {
      p[--n] = '\0';
    }
    if (n == 0)
      continue;

    /* A raw key can itself include '=' padding. */
    char *value = p;
    for (size_t i = 0; i < sizeof(prefixes) / sizeof(prefixes[0]); i++) {
      size_t len = strlen(prefixes[i]);
      if (strncmp(p, prefixes[i], len) == 0) {
        value += len;
        break;
      }
    }

    /* Strip surrounding double or single quotes. */
    size_t vlen = strlen(value);
    if (vlen >= 2 && (value[0] == '"' || value[0] == '\'') &&
        value[vlen - 1] == value[0]) {
      value[vlen - 1] = '\0';
      value++;
    }

    result = strdup(value);
    break;
  }
  fclose(fp);
  return result;
}

/* ---- Resolved SDK function pointers ---- */
typedef int (*set_license_fn)(const char *);
typedef int (*iotc_init_fn)(unsigned short udp_port);
typedef int (*iotc_schl_init_fn)(void);
typedef int (*av_init_fn)(int);
typedef int (*iotc_get_sid_fn)(void);

/* LeapFrog Baby Care 1.3.1 SDK IotcConnectInput. The SDK rejects any struct
 * whose size field is not exactly 152 with -46. */
typedef struct {
  uint32_t size;                /* 0x00, =152 */
  uint32_t authentication_type; /* 0x04, must be 0 */
  char auth_key[8];             /* 0x08, must be 8 alphanumeric chars */
  char device_region[132];      /* 0x10, NUL — the app leaves it unset */
  uint32_t timeout_sec;         /* 0x94 */
} IotcConnectInput;
_Static_assert(sizeof(IotcConnectInput) == 152, "Unexpected 1.3.1 IOTC ABI");
typedef int (*iotc_connect_byuidex_fn)(const char *, int, IotcConnectInput *);

typedef struct {
  uint32_t size;            /* 0x00, =0x38 */
  uint32_t iotc_session_id; /* 0x04 */
  uint8_t iotc_channel_id;  /* 0x08 */
  uint8_t _pad0[3];
  uint32_t timeout_sec;      /* 0x0c */
  char *account_or_identity; /* 0x10 */
  char *password_or_token;   /* 0x18 */
  uint32_t resend;           /* 0x20 */
  uint32_t security_mode;    /* 0x24 */
  uint32_t auth_type;        /* 0x28 */
  uint32_t sync_recv_data;   /* 0x2c */
  char *dtls_cipher_suites;  /* 0x30 */
} AvClientStartInArgs;

typedef struct {
  uint32_t size; /* =0x18 */
  uint32_t server_type;
  uint32_t resend;
  uint32_t two_way_streaming;
  uint32_t sync_recv_data;
  uint32_t security_mode;
} AvClientStartOutArgs;

typedef int (*av_client_start_ex_fn)(AvClientStartInArgs *,
                                     AvClientStartOutArgs *);
typedef int (*av_send_ioctl_fn)(int, uint32_t, const char *, int);
typedef int (*av_recv_ioctl_fn)(int, uint32_t *, char *, int, uint32_t);
typedef int (*av_recv_frame2_fn)(int, char *, int, void *, void *, char *, int,
                                 uint32_t *, void *);
typedef int (*av_recv_audio_fn)(int, char *, int, char *, int, unsigned int *);

/* Standard libsodium signatures for runtime loading. */
typedef int (*sodium_init_fn)(void);
typedef int (*crypto_kx_keypair_fn)(unsigned char *pk, unsigned char *sk);
typedef int (*crypto_scalarmult_fn)(unsigned char *q, const unsigned char *n,
                                    const unsigned char *p);
typedef int (*crypto_auth_hmacsha256_fn)(unsigned char *out,
                                         const unsigned char *in,
                                         unsigned long long inlen,
                                         const unsigned char *k);
typedef int (*crypto_stream_chacha20_ietf_xor_fn)(unsigned char *c,
                                                  const unsigned char *m,
                                                  unsigned long long mlen,
                                                  const unsigned char *n,
                                                  const unsigned char *k);
typedef int (*crypto_aead_chacha20poly1305_ietf_decrypt_fn)(
    unsigned char *m, unsigned long long *mlen_p, unsigned char *nsec,
    const unsigned char *c, unsigned long long clen, const unsigned char *ad,
    unsigned long long adlen, const unsigned char *npub,
    const unsigned char *k);

#define LOG(fmt, ...) fprintf(stderr, "[bridge] " fmt "\n", ##__VA_ARGS__)
#define DIE(fmt, ...)                                                          \
  do {                                                                         \
    fprintf(stderr, "[bridge] FATAL: " fmt "\n", ##__VA_ARGS__);               \
    exit(1);                                                                   \
  } while (0)

/* Each process owns a single camera session. Only the main thread calls
 * SDK teardown functions; a signal handler may run on any SDK thread. */
typedef void (*close_fn)(int);
typedef int (*connect_stop_fn)(int);
typedef void (*av_exit_fn)(int, unsigned char);
static close_fn av_stop, session_close;
static int active_av = -1, active_session = -1;
static atomic_int stopping;

static void request_stop(int signo) {
  (void)signo;
  atomic_store(&stopping, 1);
}

/* The SDK's blocking startup calls have separate cancellation APIs. Call
 * them from a helper thread, never from a signal handler. Join the helper
 * before closing the session or moving to a different startup phase. */
typedef struct {
  int sid;
  unsigned char channel;
  connect_stop_fn stop_connect;
  av_exit_fn exit_av;
  atomic_int finished;
} startup_call_t;

static void *cancel_on_stop(void *arg) {
  startup_call_t *call = arg;
  while (!atomic_load(&call->finished)) {
    if (atomic_load(&stopping)) {
      if (call->stop_connect)
        call->stop_connect(call->sid);
      else
        call->exit_av(call->sid, call->channel);
      /* A signal can arrive just before the SDK enters the blocking call. */
      usleep(100000);
    } else {
      usleep(20000);
    }
  }
  return NULL;
}

static pthread_t watch_startup(startup_call_t *call) {
  pthread_t thread;
  if (pthread_create(&thread, NULL, cancel_on_stop, call) != 0)
    DIE("could not start SDK cancellation thread");
  return thread;
}

static void finish_startup(startup_call_t *call, pthread_t thread) {
  atomic_store(&call->finished, 1);
  pthread_join(thread, NULL);
}

static void close_camera(void) {
  if (active_av >= 0)
    av_stop(active_av);
  if (active_session >= 0) {
    session_close(active_session);
    LOG("camera session closed");
  }
}

static int64_t monotonic_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void *xdlopen(const char *path) {
  void *h = dlopen(path, RTLD_NOW | RTLD_GLOBAL);
  if (!h)
    DIE("dlopen %s: %s", path, dlerror());
  LOG("dlopen ok: %s", path);
  return h;
}

static void *xdlsym(void *h, const char *sym) {
  void *p = dlsym(h, sym);
  if (!p)
    DIE("dlsym %s: %s", sym, dlerror());
  return p;
}

/* Crypto context - populated after the 0x820/0x821 handshake. */
typedef struct {
  crypto_stream_chacha20_ietf_xor_fn chacha20_ietf_xor;
  crypto_aead_chacha20poly1305_ietf_decrypt_fn chacha20poly1305_decrypt;
  uint8_t prk[32]; /* HMAC-SHA256(salt=cam_salt, data=shared) */
  int ready;       /* 1 once prk is computed */
} crypto_ctx_t;

/* Decrypt one frame in-place (out buffer must hold at least frame_len-60
 * bytes). Returns plaintext length on success, <0 on failure. */
static int decrypt_frame(crypto_ctx_t *cc, const uint8_t *frame, int frame_len,
                         uint8_t *out, int out_cap) {
  if (frame_len < 60)
    return -1;                 /* must hold key+nonce+tag */
  int ct_len = frame_len - 60; /* ciphertext length, sans tag */
  if (ct_len + 16 > out_cap)
    return -2; /* output buffer too small */

  const uint8_t *enc_key = frame + 0; /* [32B] XOR-encrypted ChaCha key */
  const uint8_t *nonce = frame + 32;  /* [12B] ChaCha20 nonce */
  const uint8_t *tag = frame + 44;    /* [16B] Poly1305 tag */
  const uint8_t *ct = frame + 60;     /* [N B] ciphertext */

  /* 1) Recover per-frame ChaCha20 key by XORing enc_key against a stream
   *    derived from PRK + nonce. */
  uint8_t k_frame[32];
  if (cc->chacha20_ietf_xor(k_frame, enc_key, 32, nonce, cc->prk) != 0)
    return -3;

  /* 2) libsodium's AEAD expects ciphertext||tag concatenated. The wire
   *    format separates them, so reassemble into a scratch buffer. We use
   *    `out` itself: write ct then tag at the end, then decrypt into the
   *    same buffer (libsodium's IETF decrypt allows in-place - input and
   *    output may alias as long as plaintext fits). To keep it simple we
   *    use a small heap buffer for the assembled ct||tag. */
  uint8_t *ct_with_tag = malloc(ct_len + 16);
  if (!ct_with_tag)
    return -4;
  memcpy(ct_with_tag, ct, ct_len);
  memcpy(ct_with_tag + ct_len, tag, 16);

  unsigned long long pt_len = 0;
  int rc = cc->chacha20poly1305_decrypt(out, &pt_len, NULL, ct_with_tag,
                                        ct_len + 16, NULL, 0, nonce, k_frame);
  free(ct_with_tag);
  if (rc != 0)
    return -5; /* auth failed */
  return (int)pt_len;
}

/* ---- audio thread ----
 *
 * The camera sends audio on the same TUTK AV session as video. The SDK
 * demuxes it into a separate FIFO that you drain via avRecvAudioData
 * on its own thread. Audio frames are encrypted with the same
 * ChaCha20-Poly1305 PRK as video, so decrypt_frame() is reused.
 *
 * LEAPFROG_AUDIO_FIFO carries G.711 to ffmpeg. The wrapper selects the
 * input codec (8 kHz mono A-law by default). LEAPFROG_AUDIO_PROBE_SEC
 * enables timed audio diagnostics without a FIFO.
 *
 * The camera mutes itself for about a second while its motor runs. ffmpeg
 * holds video back until audio arrives, so gaps are filled with silence.
 */
#define AUDIO_FRAME_BYTES 320
#define AUDIO_FRAME_MS 40
#define AUDIO_MAX_GAP_MS 100

typedef struct {
  int av;
  av_recv_audio_fn recv_audio;
  crypto_ctx_t *cc;
  int duration_sec;     /* 0 = forever */
  const char *out_path; /* NULL = no fifo output (probe-only) */
  int log_first_n;      /* log first N frames to stderr (0 = none) */
  int failed;           /* read by the main thread after pthread_join */
} audio_thread_ctx_t;

static void *audio_thread_fn(void *arg) {
  audio_thread_ctx_t *ctx = (audio_thread_ctx_t *)arg;
  char abuf[32 * 1024];
  char ainfo[64];
  uint8_t pt[32 * 1024];
  unsigned int aidx = 0;
  int got = 0, written = 0, dec_fail = 0, errs = 0, last_err = 0;
  unsigned int dropped = 0;
  int last_codec = -1, last_size = -1;
  time_t start = time(NULL);
  const char *codec_name = getenv("LEAPFROG_AUDIO_CODEC");
  uint8_t silence[AUDIO_FRAME_BYTES];
  memset(silence, codec_name && strcmp(codec_name, "mulaw") == 0 ? 0xFF : 0xD5,
         sizeof(silence));
  /* ffmpeg opens video first. Never block shutdown waiting for its reader. */
  int fd = -1;
  if (ctx->out_path) {
    while (!atomic_load(&stopping)) {
      fd = open(ctx->out_path, O_WRONLY | O_NONBLOCK);
      if (fd >= 0)
        break;
      if (errno != ENXIO && errno != EINTR) {
        LOG("audio: cannot open FIFO: %s", strerror(errno));
        ctx->failed = 1;
        atomic_store(&stopping, 1);
        return NULL;
      }
      usleep(20000);
    }
  }
  int64_t covered_ms = monotonic_ms(); /* audio is written up to here */
  while (!atomic_load(&stopping) &&
         (ctx->duration_sec == 0 || time(NULL) - start < ctx->duration_sec)) {
    int rc = ctx->recv_audio(ctx->av, abuf, sizeof(abuf), ainfo, sizeof(ainfo),
                             &aidx);
    if (rc < 0) {
      if (rc != last_err) {
        LOG("audio recv err=%d (0x%x)", rc, (unsigned)rc);
        last_err = rc;
      }
      errs++;
      /* A full or closed FIFO shows up on the next real frame. */
      while (fd >= 0 && monotonic_ms() - covered_ms > AUDIO_MAX_GAP_MS) {
        if (write(fd, silence, sizeof(silence)) < 0)
          break;
        covered_ms += AUDIO_FRAME_MS;
      }
      usleep(20 * 1000);
      continue;
    }
    got++;
    /* TUTK FRAMEINFO_t (audio variant): u16 codec, u8 flags, u8 cam_idx,
     * u8 online_num, u8 reserved[3], u32 reserved2, u32 timestamp. */
    uint16_t codec = *(uint16_t *)ainfo;
    uint8_t flags = (uint8_t)ainfo[2];
    uint32_t ts = *(uint32_t *)(ainfo + 12);
    int pt_len = -999; /* sentinel: not attempted */
    if (ctx->cc->ready && rc >= 60) {
      pt_len = decrypt_frame(ctx->cc, (uint8_t *)abuf, rc, pt, sizeof(pt));
      if (pt_len < 0)
        dec_fail++;
    }
    /* Forward successfully decrypted G.711 frames to ffmpeg. */
    if (pt_len > 0 && fd >= 0) {
      ssize_t n;
      do {
        n = write(fd, pt, pt_len);
      } while (n < 0 && errno == EINTR && !atomic_load(&stopping));
      if (n == pt_len) {
        written++;
        covered_ms = monotonic_ms();
      } else if (n < 0 && errno == EAGAIN) {
        dropped++;
        if (dropped == 1 || dropped % 100 == 0)
          LOG("audio: FIFO full, dropped %u frames", dropped);
      } else if (!atomic_load(&stopping)) {
        LOG("audio: FIFO closed or short write");
        ctx->failed = 1;
        atomic_store(&stopping, 1);
        break;
      }
    }
    if (got <= ctx->log_first_n || codec != last_codec || rc != last_size) {
      LOG("audio#%d codec=0x%02x flags=0x%02x ts=%u size=%d pt=%d", got,
          codec, flags, ts, rc, pt_len);
      last_codec = codec;
      last_size = rc;
    }
  }
  LOG("=== audio thread END  got=%d written=%d dropped=%u dec_fail=%d errs=%d ===",
      got, written, dropped, dec_fail, errs);
  if (fd >= 0)
    close(fd);
  return NULL;
}

/* ---- control mode ----
 *
 * LEAPFROG_CONTROL=1 opens a session without media and relays IOCtrls for
 * leapfrog_control.py. Both directions use one "<type> <payload>" line per
 * message, in hex. "ready" marks the end of the handshake.
 */
#define AV_ER_TIMEOUT (-20011)
#define AV_ER_DATA_NOREADY (-20012)

static int send_control_line(int av, av_send_ioctl_fn send_ioctl,
                             const char *line) {
  char payload[512];
  int len = 0, used = 0;
  unsigned type, byte;
  if (sscanf(line, "%x%n", &type, &used) != 1)
    return -1;
  line += used;
  while (*line == ' ')
    line++;
  while (len < (int)sizeof(payload) && sscanf(line, "%2x%n", &byte, &used) == 1) {
    payload[len++] = (char)byte;
    line += used;
  }
  if (*line)
    return -1;
  return send_ioctl(av, type, payload, len);
}

static int control_loop(int av, av_send_ioctl_fn send_ioctl,
                        av_recv_ioctl_fn recv_ioctl) {
  char line[1100];
  size_t used = 0;
  char payload[2048];
  struct pollfd input = {.fd = STDIN_FILENO, .events = POLLIN};

  puts("ready");
  fflush(stdout);
  while (!atomic_load(&stopping)) {
    if (poll(&input, 1, 0) > 0) {
      ssize_t n = read(STDIN_FILENO, line + used, sizeof(line) - 1 - used);
      if (n == 0)
        return EXIT_SUCCESS;
      if (n < 0 && errno != EINTR)
        return EXIT_FAILURE;
      if (n > 0)
        used += (size_t)n;
      line[used] = '\0';
      char *start = line, *end;
      while ((end = strchr(start, '\n'))) {
        *end = '\0';
        int rc = send_control_line(av, send_ioctl, start);
        if (rc < 0) {
          LOG("control send failed (rc=%d)", rc);
          return EXIT_FAILURE;
        }
        start = end + 1;
      }
      used = strlen(start);
      memmove(line, start, used + 1);
      if (used == sizeof(line) - 1) {
        LOG("control line too long");
        return EXIT_FAILURE;
      }
    }

    uint32_t type = 0;
    int n = recv_ioctl(av, &type, payload, sizeof(payload), 50);
    if (n == AV_ER_TIMEOUT || n == AV_ER_DATA_NOREADY)
      continue;
    if (n < 0) {
      LOG("control session lost (rc=%d)", n);
      return EXIT_FAILURE;
    }
    printf("%x ", type);
    for (int i = 0; i < n; i++)
      printf("%02x", (unsigned char)payload[i]);
    putchar('\n');
    if (fflush(stdout))
      return EXIT_FAILURE;
  }
  return EXIT_SUCCESS;
}

int main(void) {
  /* Until we allocate a session there is nothing to close. Keep default
   * SIGTERM handling during SDK initialisation and blocking LAN discovery. */
  if (signal(SIGPIPE, SIG_IGN) == SIG_ERR)
    DIE("could not ignore SIGPIPE");
  const char *uid = getenv("LEAPFROG_UID");
  const char *password = getenv("LEAPFROG_PASSWORD");
  if (!uid || !*uid || !password || !*password)
    DIE("missing LEAPFROG_UID or LEAPFROG_PASSWORD");
  const char *duration_env = getenv("LEAPFROG_DURATION");
  int duration = duration_env ? atoi(duration_env) : 0; /* 0 = forever */

  IotcConnectInput ci = {.size = sizeof(ci), .timeout_sec = 10};
  const char *token = getenv("LEAPFROG_CONNECT_TOKEN");
  if (!token || strlen(token) != sizeof(ci.auth_key))
    DIE("set LEAPFROG_CONNECT_TOKEN (8 bytes)");
  memcpy(ci.auth_key, token, sizeof(ci.auth_key));

  /* License key: env > key file. Not embedded — deployment supplies it. */
  const char *license_env = getenv("LEAPFROG_LICENSE_KEY");
  const char *license_path = getenv("LEAPFROG_LICENSE_KEY_FILE");
  char *license_key = NULL;
  if (license_env && *license_env) {
    license_key = strdup(license_env);
  } else if (license_path && *license_path) {
    license_key = load_license_key(license_path);
    if (!license_key) {
      fprintf(stderr, "[bridge] FATAL: could not read license key from '%s'\n",
              license_path);
      return 1;
    }
  } else {
    fprintf(stderr,
            "[bridge] FATAL: no license key — set LEAPFROG_LICENSE_KEY or "
            "LEAPFROG_LICENSE_KEY_FILE\n");
    return 1;
  }

  /* Load the optional getaddrinfo() shim before the SDK libraries. */
  {
    void *h = dlopen("/data/local/tmp/libdnsfix.so", RTLD_NOW | RTLD_GLOBAL);
    if (h)
      LOG("dlopen ok: /data/local/tmp/libdnsfix.so (chroot DNS shim active)");
  }

  void *libGlobal = xdlopen("/data/local/tmp/libTUTKGlobalAPIs.so");
  void *libIOTC = xdlopen("/data/local/tmp/libIOTCAPIs.so");
  void *libAV = xdlopen("/data/local/tmp/libAVAPIs.so");
  void *libSodium = xdlopen("/data/local/tmp/libsodium.so");

  /* Resolve SDK symbols */
  set_license_fn set_license =
      (set_license_fn)xdlsym(libGlobal, "TUTK_SDK_Set_License_Key");
  typedef int (*set_region_code_fn)(const char *);
  set_region_code_fn set_region = (set_region_code_fn)dlsym(libGlobal, "TUTK_SDK_Set_Region_Code");
  iotc_init_fn iotc_init = (iotc_init_fn)xdlsym(libIOTC, "IOTC_Initialize2");
  iotc_schl_init_fn schl_init =
      (iotc_schl_init_fn)xdlsym(libIOTC, "IOTC_sCHL_initialize");
  av_init_fn av_init = (av_init_fn)xdlsym(libAV, "avInitialize");
  iotc_get_sid_fn get_sid =
      (iotc_get_sid_fn)xdlsym(libIOTC, "IOTC_Get_SessionID");
  iotc_connect_byuidex_fn iotc_connect_byuidex =
      (iotc_connect_byuidex_fn)xdlsym(libIOTC, "IOTC_Connect_ByUIDEx");
  connect_stop_fn stop_connect =
      (connect_stop_fn)xdlsym(libIOTC, "IOTC_Connect_Stop_BySID");
  av_exit_fn exit_av = (av_exit_fn)xdlsym(libAV, "avClientExit");
  av_client_start_ex_fn av_start_ex =
      (av_client_start_ex_fn)xdlsym(libAV, "avClientStartEx");
  av_stop = (close_fn)xdlsym(libAV, "avClientStop");
  session_close = (close_fn)xdlsym(libIOTC, "IOTC_Session_Close");
  if (atexit(close_camera) != 0)
    DIE("could not register session cleanup");
  av_send_ioctl_fn send_ioctl = (av_send_ioctl_fn)xdlsym(libAV, "avSendIOCtrl");
  av_recv_ioctl_fn recv_ioctl = (av_recv_ioctl_fn)xdlsym(libAV, "avRecvIOCtrl");
  av_recv_frame2_fn recv_frame =
      (av_recv_frame2_fn)xdlsym(libAV, "avRecvFrameData2");

  /* Resolve libsodium symbols */
  sodium_init_fn sodium_init = (sodium_init_fn)xdlsym(libSodium, "sodium_init");
  crypto_kx_keypair_fn kx_keypair =
      (crypto_kx_keypair_fn)xdlsym(libSodium, "crypto_kx_keypair");
  crypto_scalarmult_fn scalarmult =
      (crypto_scalarmult_fn)xdlsym(libSodium, "crypto_scalarmult");
  crypto_auth_hmacsha256_fn hmac256 =
      (crypto_auth_hmacsha256_fn)xdlsym(libSodium, "crypto_auth_hmacsha256");
  crypto_ctx_t cc = {0};
  cc.chacha20_ietf_xor = (crypto_stream_chacha20_ietf_xor_fn)xdlsym(
      libSodium, "crypto_stream_chacha20_ietf_xor");
  cc.chacha20poly1305_decrypt =
      (crypto_aead_chacha20poly1305_ietf_decrypt_fn)xdlsym(
          libSodium, "crypto_aead_chacha20poly1305_ietf_decrypt");

  int rc;

  /* 1) License — required. Without it IOTC_Initialize2 fails with
   * -1005 (NO_LICENSE_KEY); a wrong key gives -1004. */
  rc = set_license(license_key);
  LOG("TUTK_SDK_Set_License_Key = %d", rc);
  if (rc < 0)
    DIE("license rejected (rc=%d) — key invalid for this app build", rc);

  /* Keep the SDK default unless the deployment explicitly selects a region. */
  const char *region = getenv("LEAPFROG_TUTK_REGION");
  if (region && *region) {
    if (!set_region)
      DIE("this SDK does not support LEAPFROG_TUTK_REGION");
    rc = set_region(region);
    if (rc < 0)
      DIE("SDK rejected LEAPFROG_TUTK_REGION (rc=%d)", rc);
  }

  /* 2) sodium_init (mandatory before any libsodium primitive on some platforms)
   */
  rc = sodium_init();
  LOG("sodium_init = %d", rc);
  if (rc < 0)
    DIE("sodium_init failed");

  /* 3) Let the SDK select a local UDP port for each process. Preloaded
   * cameras can start in the same second and share a network namespace. */
  rc = iotc_init(0);
  LOG("IOTC_Initialize2 = %d", rc);
  if (rc < 0)
    DIE("IOTC_Initialize2 failed");

  rc = av_init(16);
  LOG("avInitialize = %d", rc);
  if (rc < 0)
    DIE("avInitialize failed");

  rc = schl_init();
  LOG("IOTC_sCHL_initialize = %d", rc);
  if (rc < 0)
    DIE("IOTC_sCHL_initialize failed");

  /* Give IOTC_Initialize2's background master-server thread time to connect */
  {
    int init_wait = getenv("LEAPFROG_INIT_WAIT_MS") ? atoi(getenv("LEAPFROG_INIT_WAIT_MS")) : 3000;
    if (init_wait > 0) {
      LOG("waiting %dms for SDK master-server thread...", init_wait);
      struct timespec ts = {init_wait / 1000, (init_wait % 1000) * 1000000L};
      nanosleep(&ts, NULL);
    }
  }

  /* 4) Populate the SDK's LAN cache before connecting. Only log counts;
   * the result records contain device identifiers and IP addresses. */
  typedef int (*set_lan_port_fn)(unsigned short);
  set_lan_port_fn set_lan_port =
      (set_lan_port_fn)dlsym(libIOTC, "IOTC_Set_LanSearchPort");
  unsigned short lan_port =
      getenv("LEAPFROG_LAN_SEARCH_PORT")
          ? (unsigned short)atoi(getenv("LEAPFROG_LAN_SEARCH_PORT"))
          : 32762;
  if (set_lan_port) {
    int rc_port = set_lan_port(lan_port);
    LOG("IOTC_Set_LanSearchPort(%u) = %d", lan_port, rc_port);
  } else {
    LOG("IOTC_Set_LanSearchPort not in libIOTCAPIs.so — using SDK default "
        "port");
  }

  typedef int (*lan_search_fn)(void *, int, int);
  typedef int (*lan_search2_fn)(const char *, void *, int, int);
  lan_search_fn lan_search = (lan_search_fn)dlsym(libIOTC, "IOTC_Lan_Search");
  lan_search2_fn lan_search2 = (lan_search2_fn)dlsym(libIOTC, "IOTC_Lan_Search2");
  int lan_ms = getenv("LEAPFROG_LAN_SEARCH_MS")
                   ? atoi(getenv("LEAPFROG_LAN_SEARCH_MS"))
                   : 3000;
  /* LEAPFROG_CAMERA_IP: skip broadcast, send unicast directly to camera.
   * Useful when WiFi AP isolation or interface routing blocks UDP broadcast. */
  const char *camera_ip = getenv("LEAPFROG_CAMERA_IP");

  if (camera_ip && *camera_ip && lan_search2 && lan_ms > 0) {
    char results[8 * 256] = {0};
    int found = lan_search2(camera_ip, results, 8, lan_ms);
    LOG("IOTC_Lan_Search2 = %d device(s) (%dms)", found, lan_ms);
  } else if (lan_search && lan_ms > 0) {
    char results[8 * 256] = {0};
    int found = lan_search(results, 8, lan_ms);
    LOG("IOTC_Lan_Search = %d device(s) on LAN (%dms scan)", found, lan_ms);
  } else if (!lan_search) {
    LOG("IOTC_Lan_Search not in libIOTCAPIs.so — skipping LAN scan");
  } else {
    LOG("IOTC_Lan_Search skipped (LEAPFROG_LAN_SEARCH_MS=0)");
  }

  struct sigaction sa = {.sa_handler = request_stop};
  sigemptyset(&sa.sa_mask);
  if (sigaction(SIGTERM, &sa, NULL) || sigaction(SIGINT, &sa, NULL))
    DIE("could not install session shutdown handlers");
  if (atomic_load(&stopping))
    return 0;
  int sid = get_sid();
  if (sid < 0)
    DIE("IOTC_Get_SessionID failed (rc=%d)", sid);
  startup_call_t connect_call = {.sid = sid, .stop_connect = stop_connect};
  pthread_t watcher = watch_startup(&connect_call);
  int session = iotc_connect_byuidex(uid, sid, &ci);
  finish_startup(&connect_call, watcher);
  active_session = session;
  if (atomic_load(&stopping))
    return 0;
  if (session < 0)
    DIE("IOTC_Connect_ByUIDEx failed (rc=%d)", session);
  LOG("IOTC_Connect_ByUIDEx(sid=%d) = %d", sid, session);

  /* 5) Open the AV channel. The application handshake follows below. */
  AvClientStartInArgs in = {0};
  AvClientStartOutArgs out = {0};
  int channel_id =
      getenv("LEAPFROG_IOTC_CHANNEL") ? atoi(getenv("LEAPFROG_IOTC_CHANNEL")) : 0;
  const char *account =
      getenv("LEAPFROG_ACCOUNT") ? getenv("LEAPFROG_ACCOUNT") : "admin";

  in.size = sizeof(in);
  in.iotc_session_id = (uint32_t)session;
  in.iotc_channel_id = (uint8_t)channel_id;
  in.timeout_sec = 30;
  in.account_or_identity = (char *)account;
  in.password_or_token = (char *)password;
  in.resend = 1;
  in.security_mode = 1;
  in.auth_type = 0;
  in.sync_recv_data = 0;
  in.dtls_cipher_suites = NULL;
  out.size = sizeof(out);
  startup_call_t av_call = {
      .sid = session, .channel = in.iotc_channel_id, .exit_av = exit_av};
  watcher = watch_startup(&av_call);
  int av = av_start_ex(&in, &out);
  finish_startup(&av_call, watcher);
  active_av = av;
  if (atomic_load(&stopping))
    return 0;
  LOG("avClientStartEx = %d  serv=%u resend=%u sec=%u 2way=%u", av,
      out.server_type, out.resend, out.security_mode, out.two_way_streaming);
  if (av < 0)
    DIE("avClientStartEx failed");

  /* 6) Pre-handshake IOCtrls:
   *     0xff (4B zeros) - pre-init / new-session marker
   *     0x330 DEVINFO_REQ (20B) - request device info
   *     (Note: 0x1ff IPCAM_START is sent AFTER the handshake, NOT here.
   *      Sending it before auth puts the camera in low-rate snapshot
   *      mode for our session.) */
  char z4[4] = {0};
  char devinfo_req[20] = {0, 1, 0x12, 0x34};
  for (int i = 4; i < 20; i++)
    devinfo_req[i] = (char)(rand() & 0xff);

  rc = send_ioctl(av, 0xff, z4, 4);
  LOG("avSendIOCtrl(0x0ff PRE_INIT, 4B) = %d", rc);
  usleep(50 * 1000);

  rc = send_ioctl(av, 0x330, devinfo_req, 20);
  LOG("avSendIOCtrl(0x330 DEVINFO_REQ, 20B) = %d", rc);
  usleep(50 * 1000);

  /* 7) Crypto handshake.
   *
   * Generate an ephemeral X25519 keypair, send our public key in IOCtrl 0x820
   * (payload = [counter:4 LE][my_pub:32]), wait for IOCtrl 0x821 with the
   * camera's pubkey + 32B salt, then derive the per-session PRK.
   *
   *   Outbound:  IOCtrl 0x820  payload [counter:4 LE][my_pub:32]            (36
   * B) Inbound:   IOCtrl 0x821  payload [status:4][valid:4][?:4]
   *                                    [cam_pub:32][cam_salt:32] (≥76 B)
   *
   *   shared = X25519(my_priv, cam_pub)
   *   PRK    = HMAC-SHA256(key=cam_salt, data=shared)            //
   * HKDF-Extract
   *
   * Per-frame:  K_frame = ChaCha20-IETF-XOR(enc_key, nonce, key=PRK)
   *             plaintext = ChaCha20-Poly1305-IETF(ciphertext+tag, nonce,
   * K_frame)
   */
  uint8_t my_pub[32], my_priv[32];
  if (kx_keypair(my_pub, my_priv) != 0)
    DIE("crypto_kx_keypair failed");

  uint8_t hs_req[36];
  uint32_t counter = 1;
  memcpy(hs_req, &counter, 4); /* little-endian on aarch64 */
  memcpy(hs_req + 4, my_pub, 32);

  rc = send_ioctl(av, 0x820, (char *)hs_req, 36);
  LOG("avSendIOCtrl(0x820 HANDSHAKE_REQ, 36B) = %d", rc);

  /* Drain incoming IOCtrls until we see 0x821 (or timeout after ~3 seconds). */
  char ioctl_buf[1024];
  uint32_t got_type = 0;
  int got_len = 0;
  int hs_ok = 0;
  for (int attempt = 0; attempt < 60; attempt++) {
    if (atomic_load(&stopping))
      return 0;
    got_type = 0;
    rc = recv_ioctl(av, &got_type, ioctl_buf, sizeof(ioctl_buf), 50 /*ms*/);
    if (rc < 0)
      continue; /* timeout/empty - keep polling */
    LOG("avRecvIOCtrl: type=0x%x len=%d", got_type, rc);
    if (got_type == 0x821) {
      got_len = rc;
      hs_ok = 1;
      break;
    }
  }
  if (!hs_ok)
    DIE("did not receive IOCtrl 0x821 within ~3s");
  if (got_len < 76)
    DIE("0x821 too short (%d bytes, need >=76)", got_len);

  int32_t status = *(int32_t *)(ioctl_buf + 0);
  int32_t valid = *(int32_t *)(ioctl_buf + 4);
  int32_t word3 = *(int32_t *)(ioctl_buf + 8);
  uint8_t *cam_pub = (uint8_t *)(ioctl_buf + 12);
  uint8_t *cam_salt = (uint8_t *)(ioctl_buf + 44);
  LOG("0x821: status=%d valid=%d word3=%d", status, valid, word3);
  if (status != 0 || valid != 1)
    DIE("0x821 negative ack: status=%d valid=%d", status, valid);

  /* shared = X25519(my_priv, cam_pub) */
  uint8_t shared[32];
  if (scalarmult(shared, my_priv, cam_pub) != 0)
    DIE("crypto_scalarmult failed");

  /* PRK = HMAC-SHA256(key=cam_salt, data=shared)  - HKDF-Extract */
  if (hmac256(cc.prk, shared, 32, cam_salt) != 0)
    DIE("hmac_sha256 failed");
  cc.ready = 1;

  /* 7b) Send the stream startup controls in order. */
  {
    uint32_t auth_ack_val = (uint32_t)(getenv("LEAPFROG_AUTH_ACK_VAL")
                                           ? atoi(getenv("LEAPFROG_AUTH_ACK_VAL"))
                                           : 1);
    char buf_7be[8] = {0};
    *(uint32_t *)buf_7be = auth_ack_val;
    rc = send_ioctl(av, 0x7be, buf_7be, 8);
    LOG("avSendIOCtrl(0x7be, 8B) = %d", rc);
    usleep(30 * 1000);

    const char *control = getenv("LEAPFROG_CONTROL");
    if (control && strcmp(control, "1") == 0)
      return control_loop(av, send_ioctl, recv_ioctl);

    struct {
      uint32_t code;
      const char *name;
      int len;
      uint8_t b0;
    } post_hs[] = {
        {0x328, "GETSUPPORTSTREAM", 4, 0},
        {0x328, "GETSUPPORTSTREAM", 4, 0},
        {0x32a, "GETAUDIOOUTFORMAT", 8, 0},
        {0x74b, "unknown", 4, 0},
        {0x7a4, "unknown", 4, 0},
        {0x7b0, "unknown", 4, 0},
        {0x733, "unknown", 4, 0},
        {0x7d6, "unknown", 4, 0},
        {0x719, "HD_TRIGGER", 8, 0},
        {0x300, "AUDIOSTART", 8, 0},       /* IPCAM_AUDIOSTART_REQ */
        {0x1ff, "IPCAM_START", 8, 0},
    };
    char buf16[16] = {0};
    for (size_t i = 0; i < sizeof(post_hs) / sizeof(post_hs[0]); i++) {
      memset(buf16, 0, sizeof(buf16));
      buf16[0] = post_hs[i].b0;
      rc = send_ioctl(av, post_hs[i].code, buf16, post_hs[i].len);
      LOG("avSendIOCtrl(0x%03x %-22s %dB) = %d", post_hs[i].code,
          post_hs[i].name, post_hs[i].len, rc);
      usleep(30 * 1000);
    }
  }

  /* 7c) Optional diagnostics: log control metadata only. */
  {
    int drain_sec = getenv("LEAPFROG_DRAIN_IOCTL_SEC")
                        ? atoi(getenv("LEAPFROG_DRAIN_IOCTL_SEC"))
                        : 0;
    if (drain_sec > 0) {
      char drain_buf[2048];
      time_t drain_start = time(NULL);
      int seen = 0;
      LOG("=== draining IOCtrl responses for %ds ===", drain_sec);
      while (!atomic_load(&stopping) && time(NULL) - drain_start < drain_sec) {
        uint32_t type = 0;
        int n = recv_ioctl(av, &type, drain_buf, sizeof(drain_buf), 100);
        if (n < 0)
          continue;
        seen++;
        LOG("IOCtrl-rx #%d: type=0x%03x len=%d", seen, type, n);
      }
      LOG("=== drain done (saw %d IOCtrl responses) ===", seen);
    }
  }

  /* 7d) ffmpeg waits for the audio FIFO when audio is enabled. Fail the
   * session if the writer cannot start, so the wrapper can clean up. */
  pthread_t audio_thread;
  int audio_started = 0;
  audio_thread_ctx_t actx = {0};
  {
    const char *audio_fifo = getenv("LEAPFROG_AUDIO_FIFO");
    int audio_probe_sec = getenv("LEAPFROG_AUDIO_PROBE_SEC")
                              ? atoi(getenv("LEAPFROG_AUDIO_PROBE_SEC"))
                              : 0;
    if (audio_fifo || audio_probe_sec > 0) {
      av_recv_audio_fn recv_audio =
          (av_recv_audio_fn)dlsym(libAV, "avRecvAudioData");
      if (!recv_audio) {
        if (audio_fifo)
          DIE("avRecvAudioData unavailable; set LEAPFROG_DISABLE_AUDIO=1 for video only");
        LOG("avRecvAudioData unavailable; skipping audio diagnostics");
      } else {
        actx.av = av;
        actx.recv_audio = recv_audio;
        actx.cc = &cc;
        /* If a fifo is set we run forever; if probe-only, run for the
         * configured probe duration. */
        actx.duration_sec = audio_fifo ? 0 : audio_probe_sec;
        actx.out_path = audio_fifo;
        actx.log_first_n = audio_probe_sec > 0 ? 20 : 5;
        if (pthread_create(&audio_thread, NULL, audio_thread_fn, &actx) != 0)
          DIE("could not start audio thread");
        audio_started = 1;
      }
    }
  }

  /* 8) Receive frames and decrypt. */
  if (duration > 0)
    LOG("receiving frames for %d s", duration);
  else
    LOG("receiving frames continuously");
  char *buf = malloc(5 * 1024 * 1024);
  uint8_t *ptbuf = malloc(5 * 1024 * 1024);
  char info[24];
  uint32_t idx = 0;
  uint32_t frame_no = 0;
  int frames = 0, decrypted = 0, decrypt_fail = 0, passthrough = 0;
  int err_count = 0;
  int last_err = 0;
  int status_code = EXIT_SUCCESS;
  const int64_t start = monotonic_ms();
  int64_t last_video = start;
  while (!atomic_load(&stopping)) {
    int64_t now = monotonic_ms();
    if (duration > 0 && now - start >= (int64_t)duration * 1000)
      break;
    /* Audio may still be flowing, so a muxed stream timeout isn't enough. */
    if (now - last_video >= 15000) {
      LOG("no usable video frame for 15 seconds; closing stalled session");
      status_code = EXIT_FAILURE;
      break;
    }
    rc = recv_frame(av, buf, 5 * 1024 * 1024, NULL, NULL, info, 24, &idx,
                    &frame_no);
    if (rc <= 0) {
      err_count++;
      if (rc != last_err) {
        LOG("recv_frame err=%d (0x%x)", rc, (unsigned)rc);
        last_err = rc;
      }
      usleep(20 * 1000);
      continue;
    }
    frames++;
    const uint8_t *out_buf = (uint8_t *)buf;
    int out_len = rc;

    /* Encrypted frames are always >= 60 bytes (key+nonce+tag minimum).
     * Smaller frames are banner-mode passthrough (or impossible). */
    if (cc.ready && rc >= 60) {
      int n = decrypt_frame(&cc, (uint8_t *)buf, rc, ptbuf, 5 * 1024 * 1024);
      if (n >= 0) {
        out_buf = ptbuf;
        out_len = n;
        decrypted++;
      } else {
        /* Decrypt failed - could be unencrypted banner frame mixed in
         * during transition, or genuine corruption. Drop and log. */
        decrypt_fail++;
        if (decrypt_fail <= 5)
          LOG("decrypt fail rc=%d frame#%d size=%d", n, frames, rc);
        continue;
      }
    } else {
      passthrough++;
    }

    if (out_len <= 0)
      continue;
    if (frames <= 5 || frames % 30 == 0) {
      uint16_t codec = *(uint16_t *)info;
      LOG("frame#%d codec=%u in=%d out=%d (dec=%d pass=%d fail=%d)", frames,
          codec, rc, out_len, decrypted, passthrough, decrypt_fail);
    }
    static const unsigned char prefix[4] = {0, 0, 0, 1};
    if (out_len >= 4 && out_buf[0] == 0 && out_buf[1] == 0 && out_buf[2] == 0) {
      if (out_buf[3] == 1) {
        /* Annex-B already, write as-is */
        fwrite(out_buf, 1, out_len, stdout);
      } else {
        fwrite(prefix, 1, 4, stdout);
        fwrite(out_buf + 4, 1, out_len - 4, stdout);
      }
    } else {
      fwrite(prefix, 1, 4, stdout);
      fwrite(out_buf, 1, out_len, stdout);
    }
    if (fflush(stdout) || ferror(stdout))
      break;
    last_video = monotonic_ms();
  }
  atomic_store(&stopping, 1);
  if (audio_started) {
    pthread_join(audio_thread, NULL);
    if (actx.failed)
      status_code = EXIT_FAILURE;
  }
  LOG("totals: frames=%d  decrypted=%d  passthrough=%d  decrypt_fail=%d  "
      "err=%d  last_err=%d (0x%x)",
      frames, decrypted, passthrough, decrypt_fail, err_count, last_err,
      (unsigned)last_err);
  free(buf);
  free(ptbuf);
  return status_code;
}
