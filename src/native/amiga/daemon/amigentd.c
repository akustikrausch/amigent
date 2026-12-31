/*
 * amigentd: the front screen as 64x64 tiles, mouse and keyboard, and command
 * channels for command lines and files, over TCP; with AmiSSL also over TLS.
 * The wire format is in docs/PROTOCOL.md. MIT licence, see LICENSE.
 *
 *   amigentd [PORT <n>] [SETUP] [KEY <file>] [QUIET] [TLSONLY] [NOTEXT] [NODEBUG]
 *
 * SETUP also accepts files (PUT) and command lines (RUN) until SETUP_END.
 * TLSONLY: remote plaintext is refused whether or not the TLS port opened.
 * Loopback stays open for the TLS pump, and SETUP keeps the plain port open.
 * NOTEXT, NODEBUG: don't record the text programs draw, or their debug output.
 * From Workbench the same come as tool types: PORT=<n>, SETUP, KEY=<file>, QUIET,
 * TLSONLY.
 */

#include <exec/types.h>
#include <exec/memory.h>
#include <exec/execbase.h>
#include <exec/resident.h>
#include <dos/dos.h>
#include <dos/dostags.h>
#include <dos/dosextens.h>
#include <intuition/intuitionbase.h>
#include <intuition/screens.h>
#include <intuition/classes.h>
#include <intuition/imageclass.h>
#include <devices/input.h>
#include <devices/inputevent.h>
#include <devices/timer.h>
#include <devices/trackdisk.h>
#include <dos/filehandler.h>
#include <graphics/gfx.h>
#include <graphics/gfxbase.h>
#include <graphics/view.h>
#include <graphics/modeid.h>
#include <graphics/displayinfo.h>
#include <graphics/clip.h>
#include <graphics/layers.h>
#include <graphics/rastport.h>
#include <graphics/text.h>
#include <stdlib.h>
#include <workbench/startup.h>
#include <workbench/workbench.h>
#include <proto/exec.h>
#include <proto/timer.h>
#include <proto/dos.h>
#include <proto/intuition.h>
#include <proto/graphics.h>
#include <proto/keymap.h>
#include <proto/icon.h>
#include <proto/bsdsocket.h>
#include <proto/rexxsyslib.h>
#include <proto/commodities.h>
#include <proto/potgo.h>
#include <resources/potgo.h>
#include <libraries/commodities.h>
#include <rexx/storage.h>
#include <rexx/errors.h>
#include <netinet/tcp.h>
#include <sys/errno.h>
#include <sys/ioctl.h>
#include <string.h>

/* The SDK vbcc builds with here has the CGX inline stubs but no clib or
 * cybergraphx headers; the values below are from cybergraphx/cybergraphics.h.
 * GCC takes the headers that come with its toolchain, and the inline macros
 * it uses for the library calls declared in this file. */
#if defined(__amigaos4__)
/* AmigaOS 4: the SDK's own headers; calls go through interfaces, see os4compat.h. */
#include <proto/cybergraphics.h>
#include <cybergraphx/cybergraphics.h>
#include <proto/layers.h>
#elif defined(__VBCC__)
extern struct Library *CyberGfxBase;
#include <inline/cybergraphics_protos.h>

#define RECTFMT_RGB 0
#define CYBRMATTR_BPPIX 0x80000002
#define CYBRMATTR_ISCYBERGFX 0x80000008
#elif !defined(AMIGENT_APOLLO)
/* Classic and Emu68 GCC builds take the toolchain's own cybergraphics
 * headers and inline stubs. */
#include <proto/cybergraphics.h>
#include <cybergraphx/cybergraphics.h>
#include <inline/macros.h>
#else
/* ApolloCrossDev's GCC 6.50 Stable ships no cybergraphics headers. The four
 * calls below are the ones this file makes, implemented in gcc_support.c at
 * the same offsets as the vbcc stubs. Apollo builds only. */
#include <inline/macros.h>
#include <utility/tagitem.h>
ULONG GetCyberMapAttr(struct BitMap *bm, ULONG attr);
void ReadPixelArray(APTR dest, ULONG destx, ULONG desty, ULONG destmod, struct RastPort *rp,
                    ULONG srcx, ULONG srcy, ULONG sizex, ULONG sizey, ULONG format);
APTR LockBitMapTagList(APTR bitmap, struct TagItem *tags);
void UnLockBitMap(APTR handle);
#define RECTFMT_RGB 0
#define CYBRMATTR_BPPIX 0x80000002
#define CYBRMATTR_ISCYBERGFX 0x80000008
#endif

#ifdef AMIGENT_APOLLO
/* The 68000 probe and this daemon share the identification. AUDIO is opcode
 * 49 on this build; EMU68 stays on opcode 48. */
#include "apollo_audio.h"
BOOL apollo_os_here(void);
UWORD apollo_board(void);
const char *apollo_board_name(UWORD board);
BOOL apollo_mmio_hit(ULONG at, ULONG n);
static volatile LONG audio_hold;
static volatile LONG audio_wait;
static struct Task *volatile audio_task;
#endif

#ifdef __amigaos4__
#include "os4compat.h"
#endif

#define PROTOCOL_VERSION 8
#define NAMES_MAX 4096  /* SYSINFO ports= and tasks= */
#define DEFAULT_PORT 6801
#define TILE 64
#define RGB_TILES 2  /* tiles read in one go: 24 KB, so a 1 MB A500+ still copes */
#define RGB_MAX (512L * 512)  /* FRAME_RGB: most pixels at once */
/* Menu boxes relative to Intuition's layout numbers, found on OS 3.2. */
#define MENU_X 0
#define MENU_Y 0
#define SUB_X 0
#define SUB_Y 0
#define IDLE_SECONDS 120
#define MAX_AGE_MS 500
#define SETTLE_MS 250
#define DIRECT_AGE_MS 100  /* MAX_AGE_MS for a screen read straight from the card, see "direct" */
#define IO_SECONDS 30
#define LISTEN_QUEUE 10  /* our port: plain clients and the TLS pumps, several at once */
#define PAUSE_MAX 65535  /* seconds, about 18 hours: what INFO's u16 can tell */
#define OUT_SIZE 16384
#define SEND_BUFFER 16384  /* little queued, so a takeover is not stuck behind it */
#define SEND_STEP 2048  /* send low water mark: writable means this much room */
/* A frame starts going out once this much is packed: early enough that the
 * line works while the CPU packs, late enough for full packets. Plipbox and
 * serial pay per packet, not per byte. */
#define SEND_EARLY 8192
/* For a client that waits for changes, also once packing took this long: the
 * first tiles of a big change are on their way while the rest is packed. */
#define SEND_EARLY_MS 20
#define CHUNK 32768
#define PENDING 12  /* connections that have not said yet what they are: the TLS pumps
                     * (up to 8) arrive together, and a slow machine takes them in turn */
#define CHANNELS 4  /* command channels next to the screen client */
#define CHANNEL_SLOTS (CHANNELS + 1)  /* the last one is kept for finding out what hangs */
#define TURN_NAME 40  /* a name in HANDS, see "turns" */
#ifndef INADDR_LOOPBACK
#define INADDR_LOOPBACK 0x7F000001
#endif
#define HELLO_SECONDS 5  /* a newcomer's key has to arrive this fast */

#ifndef UNIQUE_ID
#define UNIQUE_ID (-1)
#endif

/* GCC's bsdsocket inline takes socklen_t *, which is not LONG *. vbcc's
 * prototype takes the length as this file already passes it. __saveds is
 * vbcc's base-register reload; GCC ignores it unless -fbaserel, which this
 * daemon does not use. */
#ifndef __VBCC__
#define AMIGENT_SOCKLEN(p) ((socklen_t *)(p))
#define AMIGENT_SAVEDS
#else
#define AMIGENT_SOCKLEN(p) (p)
#define AMIGENT_SAVEDS __saveds
#endif

enum {
    CMD_INFO = 1, CMD_FRAME, CMD_MOVE, CMD_BUTTON, CMD_RAWKEY, CMD_PING,
    CMD_CHAR, CMD_PUT, CMD_RUN, CMD_SETUP_END, CMD_SCREENS, CMD_SCREEN_FRONT,
    CMD_FRAME_RGB, CMD_MOVE_REL, CMD_UITREE, CMD_MENUS, CMD_AUTH, CMD_CLIENT, CMD_PAUSE,
    CMD_CHANNEL = 20, CMD_EXEC, CMD_READ_FILE, CMD_WRITE_FILE, CMD_DIR, CMD_STAT, CMD_DELETE,
    CMD_RENAME, CMD_MAKEDIR, CMD_CHECKSUM, CMD_SYSINFO, CMD_VOLUMES,
    CMD_TEXT, CMD_WAIT, CMD_COMPRESS, CMD_TREE, CMD_DEBUGLOG,  /* protocol 5 */
    CMD_NOTE,  /* protocol 5, "note" in SYSINFO: a line for the monitor, no answer */
    CMD_LOADED, CMD_PEEK, CMD_TASKS, CMD_TASKCTL, CMD_POKE, CMD_TRACE,  /* protocol 6 */
    CMD_LOCKS, CMD_CPU, CMD_DRAG, CMD_QUIET,  /* protocol 6, "probe" in SYSINFO */
    CMD_EMU68,  /* protocol 6, "emu68" in SYSINFO */
    CMD_AUDIO,  /* protocol 6, opcode 49: ARNE mix, "audio=49" in SYSINFO (Apollo builds only) */
    CMD_PUBLISH = 50,  /* publish a verified staging file, "publish" in SYSINFO (1.9.0) */
    CMD_APPEND_AT = 51,  /* checked append, "appendat" in SYSINFO (1.9.0) */
    CMD_DEVICES = 52, CMD_RAWREAD, CMD_BLOCKSUM,  /* protocol 6, "disks" in SYSINFO, ALLOWDISKS */
    CMD_FLIGHT = 55,  /* the flight recorder, "flight" in SYSINFO */
    CMD_STUCK = 56    /* what hangs: handlers, file work, channels; "stuck" in SYSINFO */
};
#define CMD_NOTICE 57  /* "notice=1" in SYSINFO: a line for the notice window (1.7.0) */
#define CMD_HANDS 58   /* whose turn it is; "hands=1" in SYSINFO, protocol 7 (1.8.0) */
#define CMD_WINDOW_BOX 59  /* move or size a window in one step, screen link only (1.8.0) */
#define INPUT_PERSON 1 /* h of an input command: a person at the remote desktop did it (1.8.0) */

const char version[] = "$VER: amigentd 1.9.0 (14.12.2026)";

static void mon_say(UBYTE kind, const char *what, const char *arg);
static BOOL emu68_present(void);

extern struct ExecBase *SysBase;
struct Device *TimerBase;
struct IntuitionBase *IntuitionBase;
struct GfxBase *GfxBase;
struct Library *KeymapBase;
struct Library *CyberGfxBase;
struct Library *SocketBase;
struct Library *IconBase;

static struct MsgPort *input_port, *timer_port;
static struct IOStdReq *input_io;
static APTR old_window;  /* pr_WindowPtr as the Shell or Workbench gave it */
static struct timerequest *timer_io;

static LONG listener = -1, client = -1;
static LONG finder = -1;  /* UDP on the same port: answers key holders who look for us */
static UWORD plain_port;
static char trial[33];
#define TRIAL_TAG "amigent-trial/1"
static BOOL setup_mode, quit, authed, from_wb, quiet, tls_only, allow_poke;
static BOOL allow_disks;  /* DEVICES, RAWREAD, BLOCKSUM: only with ALLOWDISKS */
static ULONG client_id, owner;  /* CLIENT ids: this connection's, and whose picture ref is */

/* With a key file, every connection has to send the key first. */
#define KEY_MAX 64
static char secret_file[256] = "S:amigent.key";
static UBYTE secret[KEY_MAX];
static LONG secret_len;
static UWORD buttons;
static UBYTE prev_code[2], prev_qual[2];
static UBYTE keys_down[16];  /* raw keys pressed and not yet let go, one bit each */

/* The reference: what the clients were last sent, kept across a takeover and
 * freed when the last screen client is gone (free_pictures).
 * valid[] holds one byte per tile: bit 0 once ref has it, SEND while it is queued,
 * DIFF while cur (the screen as last read) differs from ref, LOSSY while the
 * client has it only as RGB332 (full colour, see frame_chunky()). */
#define SEND 2
#define DIFF 4
#define LOOK_ROWS 4  /* waiting for a change on a planar screen: every fourth row of pixels is compared */
#define KEPT 16  /* planar: pref has this tile already, see quick_tile() */
#define LOSSY 8
static UBYTE *ref, *cur, *valid, *rgb;
static LONG ref_w, ref_h, cols, rows;
/* Bytes a pixel in cur and ref: 1 for RGB332, 3 for full colour, which keeps
 * three planes of ref_w * ref_h bytes, red, green and blue (FRAME arg 32).
 * pix_want is what the last frame asked for; fit_frame() follows it when there
 * is memory to spare. lossy_ok: FRAME arg 64, a tile of many colours may go
 * as RGB332 while the client is busy, and in full colour once it is quiet. */
static LONG pix = 1, pix_want = 1;
static BOOL lossy_ok;
static ULONG pix_refused;  /* now_ms() when full colour last found no memory */
#define TC_RESERVE (2L << 20)  /* full colour leaves this much memory free */
#define TC_RETRY_MS 30000

/* Connections that have not yet asked for the screen or a command channel. */
static struct newcomer {
    LONG fd, have;
    UBYTE cmd[10];
    BOOL authed, screen;
    ULONG since, addr;
} pend[PENDING];

/* Command channels run in processes of their own, see channel_main. */
struct dproxy;
static struct channel {
    struct Process *proc;
    LONG id;
    volatile BOOL busy;
    volatile ULONG last;
    ULONG addr, since;  /* for CLIENTS on the ARexx port */
    volatile ULONG started;  /* now_ms() when the command in hand began, for STUCK */
    volatile UBYTE cmd;      /* that command */
    BOOL reserve;            /* the spare slot: only commands that look */
    struct dproxy *px;       /* its file helper, see FILEWAIT */
    BOOL hung;               /* a DOS call of this command ran out of time */
    char hung_what[64];      /* which, for the reply */
    char who[TURN_NAME + 1]; /* the name HANDS gave this channel, see "turns" */
    UBYTE kind;              /* and what it is: 'A' agent, 'P' person, 0 unnamed */
} chans[CHANNEL_SLOTS];
static ULONG client_addr, client_since, start_ms;
static volatile ULONG net_in, net_out;  /* bytes on all links, for the monitor */
static BYTE chan_gone = -1;  /* a channel or exec runner ended */
static LONG children;  /* channel and runner processes alive, changed under Forbid */
static ULONG runs;  /* numbers temporary names, under Forbid */

/* FILEWAIT: seconds a DOS call of a file command may take before the channel
 * leaves it to its helper and answers "timeout"; 0 makes the calls in the
 * channel itself, as before 1.7.0. */
#define FILE_WAIT 20
#define ERROR_HUNG 0x7F01  /* not AmigaDOS: the file system did not answer in time */
static ULONG file_wait = FILE_WAIT;
/* FLIGHT: seconds between snapshots, 0 is off; FLIGHTFILE where a copy goes
 * every FLIGHTSAVE minutes and after something odd (never more than once a minute). */
#define FLIGHT_SECS 10
#define FLIGHT_SAVE 5
static ULONG flight_secs = FLIGHT_SECS, flight_save = FLIGHT_SAVE;
static char flight_file[128] = "T:amigent-flight";
static struct Task *volatile flight_task;  /* the sampler, while it runs */
static void flight_note(const char *what, const char *arg);
static BOOL ram_ok(ULONG at, ULONG n);
static BOOL os4_here(void);
struct fl_ring;
static struct fl_ring *fl_ring;  /* the flight recorder's snapshots, NULL when off */
struct keep;
static struct keep *keep;  /* what survives a warm restart, see "keep" */
static BOOL keep_reused;   /* found from before a warm restart */
static void keep_close(void);
static LONG hung_now(char *what, LONG size, ULONG *secs);

/* E clock ticks: finer than now_ms(), for differences up to an hour. */
static ULONG tick(void);
static ULONG idle_ticks;  /* spent waiting for the client's socket, see frame_waited() */

static LONG watch(fd_set *r, LONG top);
static volatile BOOL tls_ready;
static volatile BOOL tls_open;  /* the TLS port listens right now */
static BOOL newcomers(fd_set *r);

static UBYTE out[OUT_SIZE];
static LONG out_len;
/* The screen client's next command, as far as it came in. Input that turns up
 * while a reply is still going out is done at once; its answer waits in acks
 * and follows the reply, so the order on the wire stays the order asked. */
static UBYTE in_cmd[10];
static LONG in_have, nacks;
static UBYTE acks[64];
static BOOL sneak_input(void);
static void rexx_messages(void);
static ULONG rexx_signal(void);
static void cx_messages(void);
static ULONG cx_signal(void);
static UBYTE tile_buf[12 + TILE * TILE + 128];  /* a tile's head, and a classic tile: see pack() */

/* ---- network ---------------------------------------------------------- */

/* Waits until the client can take data or has some. FALSE when a newcomer asks
 * for the screen, on Ctrl-C, or after IO_SECONDS without progress. Newcomers
 * that only send their key or want a command channel are served meanwhile. */
static BOOL ready(BOOL writing)
{
    for (;;) {
        fd_set r, w;
        struct timeval tv = {IO_SECONDS, 0};
        ULONG sigs = SIGBREAKF_CTRL_C | rexx_signal() | cx_signal(), since;
        LONG n, top;

        BOOL sneak = writing && in_have < (LONG)sizeof(in_cmd) && nacks < (LONG)sizeof(acks);

        FD_ZERO(&r);
        FD_ZERO(&w);
        FD_SET(client, writing ? &w : &r);
        if (sneak)  /* the mouse doesn't queue behind a frame */
            FD_SET(client, &r);
        top = watch(&r, client);
        since = tick();
        n = WaitSelect(top + 1, &r, &w, NULL, &tv, &sigs);
        idle_ticks += tick() - since;
        if (sigs & SIGBREAKF_CTRL_C)
            quit = TRUE;
        if (sigs & rexx_signal())  /* a question from ARexx doesn't wait for the frame */
            rexx_messages();
        if (sigs & cx_signal())  /* nor does the hands-off key */
            cx_messages();
        if (n == 0 && (sigs & (rexx_signal() | cx_signal())))
            continue;
        if (n <= 0 || quit || newcomers(&r))
            return FALSE;
        if (sneak && FD_ISSET(client, &r) && !sneak_input())
            return FALSE;
        if (FD_ISSET(client, writing ? &w : &r))
            return TRUE;
    }
}

static BOOL flush(void)
{
    LONG done = 0, n;

    while (done < out_len) {
        if (!ready(TRUE))
            return FALSE;
        /* No more than the stack promised room for, so send() never blocks. */
        n = out_len - done < SEND_STEP ? out_len - done : SEND_STEP;
        n = send(client, out + done, n, 0);
        if (n < 0 && Errno() == EWOULDBLOCK)
            continue;
        if (n <= 0)
            return FALSE;
        done += n;
        net_out += n;
    }
    out_len = 0;
    return TRUE;
}

static BOOL put(const void *data, LONG len)
{
    const UBYTE *p = data;
    LONG n;

    while (len > 0) {
        if (out_len == OUT_SIZE && !flush())
            return FALSE;
        n = OUT_SIZE - out_len;
        if (n > len)
            n = len;
        memcpy(out + out_len, p, n);
        out_len += n;
        p += n;
        len -= n;
    }
    return TRUE;
}

static BOOL reply(UBYTE code)
{
    return put(&code, 1) && flush();
}

static BOOL receive(void *data, LONG len)
{
    UBYTE *p = data;
    LONG n;

    while (len > 0) {
        if (!ready(FALSE))
            return FALSE;
        n = recv(client, p, len, 0);
        if (n < 0 && Errno() == EWOULDBLOCK)
            continue;
        if (n <= 0)
            return FALSE;
        p += n;
        len -= n;
        net_in += n;
    }
    return TRUE;
}

static BOOL skip(ULONG len)
{
    UBYTE scratch[512];

    while (len > 0) {
        ULONG n = len > sizeof(scratch) ? sizeof(scratch) : len;
        if (!receive(scratch, n))
            return FALSE;
        len -= n;
    }
    return TRUE;
}

static void be16(UBYTE *p, UWORD v)
{
    p[0] = v >> 8;
    p[1] = v;
}

static void be32(UBYTE *p, ULONG v)
{
    be16(p, v >> 16);
    be16(p + 2, v);
}

/* ---- input ------------------------------------------------------------ */

/* The person at the Amiga (see "turns"): an input handler notes the last key
 * or mouse movement that did not come from us. Ours are written between
 * own_events going up and own_until, so the handler skips those; key repeats
 * of a key we hold down do not count either. */
static ULONG now_ms(void);
static volatile ULONG person_ms;
static volatile LONG own_events;
static volatile ULONG own_until;
static BOOL hands_off;  /* see "turns" */
static ULONG presence_ms;
static struct Interrupt watch_irq;
static BOOL watching;

static void own_begin(void)
{
    Forbid();
    own_events++;
    Permit();
}

static void own_end(void)
{
    Forbid();
    own_until = now_ms() + 100;  /* input.device may pass it on after DoIO returned */
    own_events--;
    Permit();
}

#if defined(__amigaos4__)
/* A native input handler gets its arguments the PowerPC way. */
static struct InputEvent *watch_input(struct InputEvent *list, APTR data)
#elif defined(__VBCC__)
static struct InputEvent *watch_input(__reg("a0") struct InputEvent *list, __reg("a1") APTR data)
#else
static struct InputEvent *watch_input(register struct InputEvent *list __asm("a0"),
                                      register APTR data __asm("a1"))
#endif
{
    struct InputEvent *e;
    ULONG now;

    if (own_events)
        return list;
    now = now_ms();
    if ((LONG)(own_until - now) > 0)
        return list;
    for (e = list; e; e = e->ie_NextEvent)
        if ((e->ie_Class == IECLASS_RAWKEY && !(e->ie_Qualifier & IEQUALIFIER_REPEAT)) ||
            (e->ie_Class == IECLASS_RAWMOUSE && (e->ie_X || e->ie_Y || e->ie_Code != IECODE_NOBUTTON))) {
            person_ms = now;
            break;
        }
    return list;
}

static void write_event(struct InputEvent *ev)
{
    GetSysTime(&ev->ie_TimeStamp);
    input_io->io_Command = IND_WRITEEVENT;
    input_io->io_Data = ev;
    input_io->io_Length = sizeof(*ev);
    input_io->io_Flags = 0;
    own_begin();
    DoIO((struct IORequest *)input_io);
    own_end();
}

#ifndef IND_ADDEVENT
#define IND_ADDEVENT (CMD_NONSTD + 15)
#endif

/* Buttons go through IND_ADDEVENT where input.device has it (V47, OS 3.2):
 * only then it keeps the button state as if the mouse had pressed it, and
 * PeekQualifier() tells programs that ask (Directory Opus and MagicMenu tell a
 * held right button from a short click that way). Keys stay on WRITEEVENT, as
 * ADDEVENT would repeat a held key by itself. */
static void write_button_event(struct InputEvent *ev)
{
    if (input_io->io_Device->dd_Library.lib_Version < 47) {
        write_event(ev);
        return;
    }
    input_io->io_Command = IND_ADDEVENT;
    input_io->io_Data = ev;
    input_io->io_Length = sizeof(*ev);
    input_io->io_Flags = 0;
    own_begin();
    DoIO((struct IORequest *)input_io);
    own_end();
}

static UWORD button_qualifiers(void)
{
    UWORD q = IEQUALIFIER_RELATIVEMOUSE;

    if (buttons & 1) q |= IEQUALIFIER_LEFTBUTTON;
    if (buttons & 2) q |= IEQUALIFIER_RBUTTON;
    if (buttons & 4) q |= IEQUALIFIER_MIDBUTTON;
    return q;
}

/* For programs that read mouse deltas and ignore absolute positions. */
static void move_by(WORD dx, WORD dy)
{
    struct InputEvent ev;

    memset(&ev, 0, sizeof(ev));
    ev.ie_Class = IECLASS_RAWMOUSE;
    ev.ie_Code = IECODE_NOBUTTON;
    ev.ie_Qualifier = button_qualifiers();
    ev.ie_X = dx;
    ev.ie_Y = dy;
    write_event(&ev);
}

static void move_to(WORD x, WORD y)
{
    struct InputEvent ev;
    struct IEPointerPixel pp;
    ULONG lock;

    lock = LockIBase(0);
    pp.iepp_Screen = IntuitionBase->FirstScreen;
    UnlockIBase(lock);
    pp.iepp_Position.X = x;
    pp.iepp_Position.Y = y;
    memset(&ev, 0, sizeof(ev));
    ev.ie_Class = IECLASS_NEWPOINTERPOS;
    ev.ie_SubClass = IESUBCLASS_PIXEL;
    ev.ie_Qualifier = button_qualifiers() & ~IEQUALIFIER_RELATIVEMOUSE;
    ev.ie_EventAddress = &pp;
    write_event(&ev);
}

/* BUTTON with arg bit 8 (1.8.0): the button through the mouse port's own pins,
 * for programs that read the hardware and not the input stream (ProTracker,
 * games, demos). Left: CIA-A port A bit 6 (/FIR0) becomes an output at 0, as the
 * button pulls the line to ground; let go, it is an input again. Right: the
 * port's pin 9 through potgo.resource (OUTLY set, DATLY 0). Nothing is ever
 * driven high, so a real mouse on the port is never fought. gameport.device
 * sees the pins as well and makes the usual input event from them, so
 * Intuition gets the click too. */
#define CIAA_PRA ((volatile UBYTE *)0xBFE001)
#define CIAA_DDRA ((volatile UBYTE *)0xBFE201)
#define POT_RIGHT 0x0C00  /* OUTLY and DATLY */
static UBYTE hw_down;  /* 1 left, 2 right held through the pins */

#ifdef __amigaos4__
/* No CIA or POTGO on AmigaOS 4 hardware, where a write there is a DSI: the
 * buttons go through input events only (SYSINFO hwbuttons=0). */
static void hw_buttons(UBYTE mask)
{
    (void)mask;
}

static void hw_release(void)
{
}

static void move_by(WORD dx, WORD dy);

static void hw_move_by(WORD dx, WORD dy)
{
    move_by(dx, dy);  /* no port counters there: the input stream is all there is */
}
#else
struct Library *PotgoBase;
static UWORD pot_bits;

static void hw_buttons(UBYTE mask)
{
    UBYTE ddra;

    mask &= 3;
    /* One read and one write of DDRA, the new value worked out in between:
     * vbcc 0.9 -O2 merged "PRA &= ~0x40" in the press branch with
     * "DDRA &= ~0x40" in the release branch, ran the first always and dropped
     * the second, so the left button never let go again. */
    Disable();
    ddra = *CIAA_DDRA;
    if (mask & 1) {
        *CIAA_PRA = (UBYTE)(*CIAA_PRA & ~0x40);  /* the latch at 0 before the pin drives */
        ddra |= 0x40;
    } else
        ddra &= (UBYTE)~0x40;
    *CIAA_DDRA = ddra;
    Enable();
    if ((mask & 2) && !pot_bits && (PotgoBase || (PotgoBase = OpenResource((STRPTR)POTGONAME))))
        if ((pot_bits = AllocPotBits(POT_RIGHT)) != POT_RIGHT) {
            if (pot_bits)
                FreePotBits(pot_bits);
            pot_bits = 0;
        }
    if (pot_bits)  /* let go: OUTLY and DATLY set, as the system keeps POTGO ($FF00) */
        WritePotgo(mask & 2 ? 0x0800 : POT_RIGHT, POT_RIGHT);
    own_until = now_ms() + 300;  /* gameport's event from these pins is ours */
    hw_down = mask;
}

static void hw_release(void)
{
    if (hw_down)
        hw_buttons(0);
    if (pot_bits) {
        WritePotgo(POT_RIGHT, POT_RIGHT);
        FreePotBits(pot_bits);
        pot_bits = 0;
    }
}

/* MOVE_REL with arg bit 8 (1.8.0): the mouse moved in the port's own counters,
 * for programs that read JOY0DAT and not the input stream (ProTracker's
 * requesters, games). JOYTEST writes the upper six bits of each counter, so a
 * step is a multiple of 4 counts and the two low bits stay. At most 64 counts a
 * frame, half of what a reader can tell from a wrap, and WaitTOF between
 * steps, so a program reading once a frame sees every one. The counters of
 * port 2 get the same value: a joystick there may see a direction for a frame.
 * input.device reads the same counters, so Intuition's pointer moves along. */
#define JOY0DAT ((volatile UWORD *)0xDFF00A)
#define JOYTEST ((volatile UWORD *)0xDFF036)
#define HW_STEP 64

static void hw_move_by(WORD dx, WORD dy)
{
    LONG left_x = dx, left_y = dy, i;

    for (i = 0; (left_x / 4 || left_y / 4) && i < 512; i++) {
        LONG sx = left_x > HW_STEP ? HW_STEP : left_x < -HW_STEP ? -HW_STEP : left_x;
        LONG sy = left_y > HW_STEP ? HW_STEP : left_y < -HW_STEP ? -HW_STEP : left_y;
        UWORD now;
        UBYTE x, y;

        sx -= sx % 4;  /* toward 0: the counters move in fours */
        sy -= sy % 4;
        Disable();
        now = *JOY0DAT;
        x = (UBYTE)((now & 0xFF) + sx);
        y = (UBYTE)((now >> 8) + sy);
        *JOYTEST = (UWORD)((y & 0xFC) << 8 | (x & 0xFC));
        Enable();
        left_x -= sx;
        left_y -= sy;
        own_until = now_ms() + 300;  /* input.device's event from these counters is ours */
        WaitTOF();
    }
}
#endif

static void set_buttons(UWORD mask)
{
    static const UWORD codes[3] = {IECODE_LBUTTON, IECODE_RBUTTON, IECODE_MBUTTON};
    struct InputEvent ev;
    int i;

    for (i = 0; i < 3; i++) {
        UWORD bit = 1 << i;
        if ((mask ^ buttons) & bit) {
            buttons ^= bit;
            memset(&ev, 0, sizeof(ev));
            ev.ie_Class = IECLASS_RAWMOUSE;
            ev.ie_Code = codes[i] | (buttons & bit ? 0 : IECODE_UP_PREFIX);
            ev.ie_Qualifier = button_qualifiers();
            write_button_event(&ev);
        }
    }
}

static ULONG now_ms(void);

/* 0x63 control, 0x66 left Amiga, 0x67 right Amiga. The keyboard pulls reset
 * when all three are down. A chord posted through input.device never reaches
 * that circuit, so the chord calls ColdReboot, the same reset C:Reboot runs.
 * Kickstart 2.04 has it. The three have to go down within CHORD_MS: a key
 * whose release never came (a client that broke off) must not turn two keys
 * pressed much later into a reset. */
#define CHORD_MS 5000
static void note_reset_chord(UBYTE code, BOOL down)
{
    static ULONG at[3];  /* when each went down, 0 while it is up */
    LONG i = code == 0x63 ? 0 : code == 0x66 ? 1 : code == 0x67 ? 2 : -1;
    ULONG ms;

    if (i < 0)
        return;
    if (!down) {
        at[i] = 0;
        return;
    }
    ms = now_ms() | 1;  /* never 0: that means up */
    at[i] = ms;
    for (i = 0; i < 3; i++)
        if (!at[i] || ms - at[i] > CHORD_MS)
            return;
    if (SysBase->LibNode.lib_Version >= 36)
        ColdReboot();
}

/* The modifier keys, raw keys $60 to $67, are the qualifier bits 0 to 7 in the
 * same order. Caps Lock (bit 2) is a state and not a key that is held. */
#define HELD_QUALIFIERS 0x00FB

static void key(UBYTE code, BOOL down, UWORD qualifier)
{
    struct InputEvent ev;

    if (down)
        keys_down[code >> 3 & 15] |= 1 << (code & 7);
    else {
        keys_down[code >> 3 & 15] &= ~(1 << (code & 7));
        /* input.device (V50) takes the qualifiers of the last key event for the
         * keys held down. A combination or a capital sends no modifier key of its
         * own, so its release names only those that are down themselves. */
        qualifier &= ~HELD_QUALIFIERS | keys_down[0x60 >> 3];
    }
    memset(&ev, 0, sizeof(ev));
    ev.ie_Class = IECLASS_RAWKEY;
    ev.ie_Code = code | (down ? 0 : IECODE_UP_PREFIX);
    ev.ie_Qualifier = qualifier;
    /* Dead keys look back at the last two keys pressed. */
    ev.ie_position.ie_dead.ie_prev1DownCode = prev_code[0];
    ev.ie_position.ie_dead.ie_prev1DownQual = prev_qual[0];
    ev.ie_position.ie_dead.ie_prev2DownCode = prev_code[1];
    ev.ie_position.ie_dead.ie_prev2DownQual = prev_qual[1];
    write_event(&ev);
    if (down) {
        prev_code[1] = prev_code[0];
        prev_qual[1] = prev_qual[0];
        prev_code[0] = code;
        prev_qual[0] = qualifier;
    }
    note_reset_chord(code, down);
}

/* A client that broke off while holding a key must not leave it down. */
static void keys_let_go(void)
{
    UBYTE code;

    for (code = 0; code < 128; code++)
        if (keys_down[code >> 3] & 1 << (code & 7))
            key(code, FALSE, 0);
}

static BOOL type_char(UWORD ch, UWORD extra)
{
    /* Both buffers as words: on a 68000 keymap.library may access them by the
     * word, and a UBYTE array on the stack can sit at an odd address. */
    UWORD in = ch << 8, buf[8];
    UBYTE *keys = (UBYTE *)buf;
    LONG n, i;

    if (ch > 255)
        return FALSE;
    n = MapANSI((STRPTR)&in, 1, (STRPTR)keys, sizeof(buf) / 2, NULL);
    if (n <= 0)
        return FALSE;
    for (i = 0; i < n; i++) {
        key(keys[2 * i], TRUE, keys[2 * i + 1] | extra);
        key(keys[2 * i], FALSE, keys[2 * i + 1] | extra);
    }
    return TRUE;
}

/* ---- screen ----------------------------------------------------------- */

/* Where a look is slow (see ahead()), cur is kept fresh between commands: after each
 * frame a reader process reads its tiles again, so the next look only checks flags. stamp[] says when a tile was last read.
 * The semaphore guards everything about the picture; both processes hold it only
 * while at priority 2, so neither waits on the other behind a busy program. */
static struct SignalSemaphore picture;
static struct Task *server, *reader;
static BYTE reader_gone = -1;
static BYTE cpu_free = -1;  /* signal from the reader to the server: nobody else wants the CPU */
#define PROBE_PRI -20       /* below everything that works, jobs in the background included */
static volatile BOOL reader_quit;
static ULONG *stamp;
static UBYTE *want;
static LONG wanted;
static struct Screen *seen;
static ULONG input_ms;

/* Milliseconds from the E clock: it only ever goes forward. The system time
 * doesn't; a clock sync can put it back, and then an uptime comes out shorter
 * than a connection that started after it. Wraps after 49 days, harmless for
 * differences. */
static ULONG now_ms(void)
{
    static ULONG khz;
    struct EClockVal ev;
    ULONG ms;

    if (!khz)
        khz = ReadEClock(&ev) / 1000;
    ReadEClock(&ev);
    ms = (ULONG)((((unsigned long long)ev.ev_hi << 32) | ev.ev_lo) / khz);
    return ms ? ms : 1;  /* 0 means never read */
}

static ULONG tick_khz;  /* ticks a millisecond */

static ULONG tick(void)
{
    struct EClockVal ev;

    if (!tick_khz)
        tick_khz = ReadEClock(&ev) / 1000;
    ReadEClock(&ev);
    return ev.ev_lo;
}

/* PAUSE: no screen is read until pause_end, so a test or a benchmark has the
 * CPU and the chip bus to itself. Mouse, keys, command channels and files go
 * on as usual. Set from the screen client, a command channel or ARexx; one
 * aligned long, so the channel processes can write it without a lock. */
static volatile ULONG pause_end;  /* now_ms() at the end, 0 while not paused */

/* Seconds of pause left, rounded up; 0 when there is none. */
static ULONG pause_left(void)
{
    ULONG end = pause_end;
    LONG left;

    if (!end)
        return 0;
    left = (LONG)(end - now_ms());
    if (left <= 0) {
        pause_end = 0;
        return 0;
    }
    return ((ULONG)left + 999) / 1000;
}

/* seconds 0 ends a pause; a new one replaces the old. */
static void set_pause(ULONG seconds)
{
    ULONG end;

    if (seconds > PAUSE_MAX)
        seconds = PAUSE_MAX;
    end = now_ms() + seconds * 1000;
    pause_end = seconds ? (end ? end : 1) : 0;  /* 0 means no pause */
}

/* Waits for sigs, or ms milliseconds when ms >= 0; returns the signals that came.
 * Instead of WaitSelect without sockets, whose timeout WinUAE's bsdsocket ignores. */
static ULONG wait_ms(LONG ms, ULONG sigs)
{
    struct MsgPort *port = ms >= 0 ? CreateMsgPort() : NULL;
    struct timerequest *t = port ? (struct timerequest *)CreateIORequest(port, sizeof(*t)) : NULL;
    ULONG got;

    if (t && OpenDevice(TIMERNAME, UNIT_VBLANK, (struct IORequest *)t, 0) == 0) {
        t->tr_node.io_Command = TR_ADDREQUEST;
        t->tr_time.tv_secs = ms / 1000;
        t->tr_time.tv_micro = ms % 1000 * 1000;
        SendIO((struct IORequest *)t);
        got = Wait(sigs | 1UL << port->mp_SigBit) & sigs;
        if (!CheckIO((struct IORequest *)t))
            AbortIO((struct IORequest *)t);
        WaitIO((struct IORequest *)t);
        CloseDevice((struct IORequest *)t);
    } else if (ms >= 0) {
        Delay(ms / 20 + 1);
        got = SetSignal(0, sigs) & sigs;
    } else
        got = Wait(sigs);
    if (t)
        DeleteIORequest((struct IORequest *)t);
    if (port)
        DeleteMsgPort(port);
    return got;
}

static BOOL tc_buffers(BOOL on);
static void raw_free(void);

static void free_frame(void)
{
    raw_free();
    FreeVec(ref);
    FreeVec(cur);
    FreeVec(valid);
    FreeVec(rgb);
    FreeVec(stamp);
    FreeVec(want);
    ref = cur = valid = rgb = want = NULL;
    stamp = NULL;
    ref_w = ref_h = wanted = 0;
    tc_buffers(FALSE);
    pix = 1;
}

/* Full colour takes three times the memory of RGB332, twice over: only when
 * that leaves TC_RESERVE free, and only in pieces the memory has. */
static BOOL tc_room(LONG w, LONG h)
{
    ULONG need = (ULONG)w * h * 3;

    return AvailMem(MEMF_ANY | MEMF_LARGEST) > need && AvailMem(MEMF_ANY) > 2 * need + TC_RESERVE;
}

/* A new screen size or pixel size starts a fresh reference: every tile counts
 * as changed. Full colour without the memory for it falls back to RGB332 and
 * asks again after TC_RETRY_MS. */
static BOOL fit_frame(LONG w, LONG h)
{
    LONG n = pix_want;

    if (w == ref_w && h == ref_h && ref &&
        (pix == n || (n == 3 && pix_refused && now_ms() - pix_refused < TC_RETRY_MS)))
        return TRUE;
    free_frame();
    if (n == 3 && !tc_room(w, h)) {
        n = 1;
        pix_refused = now_ms();
    }
    for (;;) {
        cols = (w + TILE - 1) / TILE;
        rows = (h + TILE - 1) / TILE;
        ref = AllocVec(w * h * n, MEMF_ANY);
        cur = AllocVec(w * h * n, MEMF_ANY);
        valid = AllocVec(cols * rows, MEMF_ANY | MEMF_CLEAR);
        want = AllocVec(cols * rows, MEMF_ANY | MEMF_CLEAR);
        stamp = AllocVec(cols * rows * sizeof(ULONG), MEMF_ANY | MEMF_CLEAR);
        rgb = AllocVec(RGB_TILES * TILE * TILE * 3, MEMF_ANY);
        if (ref && cur && valid && want && stamp && rgb && (n == 1 || tc_buffers(TRUE)))
            break;
        free_frame();
        if (n == 1)
            return FALSE;
        n = 1;  /* not enough after all: RGB332, and ask again later */
        pix_refused = now_ms();
    }
    if (n == 3)
        pix_refused = 0;
    pix = n;
    ref_w = w;
    ref_h = h;
    return TRUE;
}

/* ---- a program's own view (1.8.0) -------------------------------------- */

/* A program that loads a view of its own (LoadView: ProTracker, many games and
 * demos) puts that on the chipset's output, not Intuition's front screen. Then
 * the picture comes from the view: its largest visible ViewPort, dressed up as
 * a screen, so every reader below works on it unchanged. The BitMap is a copy
 * whose planes start at the ViewPort's scroll offset (RxOffset, RyOffset), so
 * the reader sees exactly the part on display. Not when a graphics card shows
 * the front screen: that is what the card's monitor has. Sprites and copper
 * colour changes are not in a view's bitplanes, as with chipset screens. */
static struct Screen view_scr;
static struct BitMap view_bm;
static APTR view_was;  /* the ViewPort and bitmap pictured last, to tell a new view */
static BOOL is_rtg(struct Screen *scr);

static struct ViewPort *largest_viewport(struct View *v)
{
    struct ViewPort *vp, *best = NULL;
    LONG i, area = 0;

    for (vp = v->ViewPort, i = 0; vp && i < 16; vp = vp->Next, i++) {
        if (!ram_ok((ULONG)vp, sizeof(*vp)))
            return NULL;
        if (!(vp->Modes & VP_HIDE) && (LONG)vp->DWidth * vp->DHeight > area) {
            area = (LONG)vp->DWidth * vp->DHeight;
            best = vp;
        }
    }
    return best;
}

/* The view a program loaded, as a screen; NULL for Intuition's own view or one
 * that can't be read. Callers hold LockIBase; nothing here waits. */
static struct Screen *program_view(struct Screen *front_scr)
{
    struct View *v = GfxBase->ActiView;
    struct ViewPort *vp;
    struct RasInfo *ri;
    struct BitMap *bm;
    struct Screen *s;
    LONG w, h, p, skip;

    if (os4_here() || !v || v == &IntuitionBase->ViewLord || is_rtg(front_scr) ||
        !ram_ok((ULONG)v, sizeof(*v)) || !(vp = largest_viewport(v)))
        return NULL;
    for (s = IntuitionBase->FirstScreen; s; s = s->NextScreen)
        if (&s->ViewPort == vp)
            return NULL;  /* a screen's own ViewPort: Intuition's picture is right */
    ri = vp->RasInfo;
    if (!vp->ColorMap || !ram_ok((ULONG)vp->ColorMap, sizeof(struct ColorMap)) || !ri ||
        !ram_ok((ULONG)ri, sizeof(*ri)) || !(bm = ri->BitMap) || !ram_ok((ULONG)bm, sizeof(*bm)) ||
        bm->Depth < 1 || bm->Depth > 8 || ri->RxOffset < 0 || ri->RyOffset < 0 || (ri->RxOffset & 7))
        return NULL;
    w = vp->DWidth;
    h = vp->DHeight;
    if (w > bm->BytesPerRow * 8 - ri->RxOffset)
        w = bm->BytesPerRow * 8 - ri->RxOffset;
    if (h > bm->Rows - ri->RyOffset)
        h = bm->Rows - ri->RyOffset;
    if (w < 16 || h < 8)
        return NULL;
    view_bm = *bm;
    skip = (LONG)ri->RyOffset * bm->BytesPerRow + ri->RxOffset / 8;
    for (p = 0; p < bm->Depth; p++)
        if (bm->Planes[p] && bm->Planes[p] != (PLANEPTR)-1)  /* V39 constant planes stay */
            view_bm.Planes[p] = bm->Planes[p] + skip;
    view_bm.Rows = h;
    memset(&view_scr, 0, sizeof(view_scr));
    InitRastPort(&view_scr.RastPort);
    view_scr.RastPort.BitMap = &view_bm;
    view_scr.ViewPort = *vp;
    view_scr.Width = w;
    view_scr.Height = h;
    view_scr.MouseX = IntuitionBase->FirstScreen->MouseX;
    view_scr.MouseY = IntuitionBase->FirstScreen->MouseY;
    return &view_scr;
}

/* What the picture shows: the front screen, or a program's own view. Callers
 * hold LockIBase. */
static struct Screen *pictured(void)
{
    struct Screen *v = program_view(IntuitionBase->FirstScreen);

    return v ? v : IntuitionBase->FirstScreen;
}

/* Locks Intuition and fits the buffers to the front screen; NULL without memory. */
static struct Screen *front(ULONG *lock)
{
    struct Screen *scr;
    APTR was;

    *lock = LockIBase(0);
    scr = pictured();
    if (!fit_frame(scr->Width, scr->Height)) {
        UnlockIBase(*lock);
        return NULL;
    }
    /* A program's view always comes as view_scr: its ViewPort and planes tell one from the next. */
    was = scr == &view_scr ? (APTR)((ULONG)GfxBase->ActiView ^ (ULONG)view_bm.Planes[0]) : NULL;
    if (scr != seen || was != view_was) {  /* same size, other screen: nothing read so far counts */
        memset(stamp, 0, cols * rows * sizeof(ULONG));
        seen = scr;
        view_was = was;
    }
    return scr;
}

/* RGB888 to RGB332 to the nearest level: rrr in bits 0-2, ggg in 3-5, bb in 6-7.
 * The PC spreads the levels over 0..255 again (k * 255 / 7, k * 255 / 3), so
 * cutting the low bits off instead would darken every colour by half a level,
 * blue by twice as much as red and green: a green-yellow cast and black
 * shadows on graphics card screens (#84). */
#define Q7(v) ((UBYTE)(((ULONG)(v) * 7 + 127) / 255))
#define Q3(v) ((UBYTE)(((ULONG)(v) * 3 + 127) / 255))
#define rgb332(r, g, b) ((UBYTE)(Q7(r) | Q7(g) << 3 | Q3(b) << 6))

/* rgb332() through a lookup a component, 256 bytes each (#43). The tables
 * reach rgb_to_332() through a pointer, so the compiler keeps them in a
 * register instead of loading the address a pixel. */
static UBYTE to332[3 * 256];
static UBYTE *to332_at;
static UBYTE islot[256];  /* index_tile(): colour to index, 0xFF for none, so again after each tile */

/* RGB332 back to RGB888 as the PC spreads it, k * 255 / 7 and k * 255 / 3
 * (floored): what a client has of a tile it got as RGB332. */
static UBYTE from332[3 * 256];

static void from332_init(void)
{
    LONG v;

    for (v = 0; v < 256; v++) {
        from332[v] = (UBYTE)((v & 7) * 255 / 7);
        from332[256 + v] = (UBYTE)((v >> 3 & 7) * 255 / 7);
        from332[512 + v] = (UBYTE)((v >> 6 & 3) * 255 / 3);
    }
}

static void tables_init(void)
{
    LONG i;

    for (i = 0; i < 256; i++) {
        islot[i] = 0xFF;
        to332[i] = Q7(i);
        to332[256 + i] = (UBYTE)(Q7(i) << 3);
        to332[512 + i] = (UBYTE)(Q3(i) << 6);
    }
    to332_at = to332;
    from332_init();
}

/* n RGB888 pixels to RGB332. */
static void rgb_to_332(const UBYTE *src, UBYTE *dst, LONG n)
{
    const UBYTE *r = to332_at, *g = r + 256, *b = r + 512;
    UBYTE *end = dst + n, c;

    while (dst < end) {
        c = r[*src++];
        c |= g[*src++];
        *dst++ = c | b[*src++];
    }
}

/* n RGB888 pixels into the planes of a full colour picture: red at r, green
 * at r + plane, blue at r + 2 * plane. */
static void rgb_split(const UBYTE *src, UBYTE *r, LONG plane, LONG n)
{
    UBYTE *g = r + plane, *b = g + plane, *end = r + n;

    while (r < end) {
        *r++ = *src++;
        *g++ = *src++;
        *b++ = *src++;
    }
}


/* One row of HAM6 or HAM8 pens from the left edge; RGB888 out from pixel skip on.
 * Top two bits: 0 = pen, 1 = blue, 2 = red, 3 = green. The data bits replace the
 * top bits of that component, the low bits stay from the pixel before. */
static void ham_row(const UBYTE *pens, LONG width, ULONG depth, const UBYTE *pal,
                    UBYTE *dst, LONG skip)
{
    UBYTE c[3], shift = depth - 2, mask = (1 << shift) - 1, up = 8 - shift;
    UBYTE low = (1 << up) - 1;
    LONG i;

    c[0] = pal[0], c[1] = pal[1], c[2] = pal[2];  /* each row starts from colour 0 */
    for (i = 0; i < width; i++) {
        UBYTE p = pens[i], data = p & mask;
        switch (p >> shift) {
        case 0: c[0] = pal[3 * data]; c[1] = pal[3 * data + 1]; c[2] = pal[3 * data + 2]; break;
        case 1: c[2] = (c[2] & low) | data << up; break;
        case 2: c[0] = (c[0] & low) | data << up; break;
        case 3: c[1] = (c[1] & low) | data << up; break;
        }
        if (i >= skip) {
            UBYTE *d = dst + 3 * (i - skip);
            d[0] = c[0], d[1] = c[1], d[2] = c[2];
        }
    }
}

/* ---- OS 2.04 ------------------------------------------------------------ */

/* Kickstart 2.04 (V37) has no GetBitMapAttr, GetRGB32 or AllocBitMap. It has
 * no graphics cards either, so every bitmap is the classic planar kind and the
 * old ways do: Depth from the struct, colours from GetRGB4, pens by hand. */
static BOOL os39;  /* graphics.library 39 or newer */

static ULONG bm_depth(struct BitMap *bm)
{
    return os39 ? GetBitMapAttr(bm, BMA_DEPTH) : bm->Depth;
}

/* n colours from first as 32 bit triples, GetRGB32 style. 4 bits a gun on
 * V37: 0xA becomes 0xAAAAAAAA, the same as V39 reports for an OCS palette. */
static void get_rgb32(struct ColorMap *cm, ULONG first, ULONG n, ULONG *out)
{
    ULONG i;

    if (os39) {
        GetRGB32(cm, first, n, out);
        return;
    }
    for (i = 0; i < n; i++) {
        ULONG v = GetRGB4(cm, first + i);
        *out++ = ((v >> 8) & 15) * 0x11111111UL;
        *out++ = ((v >> 4) & 15) * 0x11111111UL;
        *out++ = (v & 15) * 0x11111111UL;
    }
}

/* Pens of one row straight from the planes, for V37 where ReadPixelLine8
 * would want an AllocBitMap. A table fans a plane byte out to eight pens, two
 * longs at a time: c2p the way it was done before there was a blitter trick. */
static ULONG fan_hi[256], fan_lo[256];

static void pens_by_hand(struct BitMap *bm, LONG x0, LONG y, LONG width, ULONG depth, UBYTE *pens)
{
    LONG x, p;

    if (!fan_hi[255])
        for (x = 0; x < 256; x++)
            for (p = 0; p < 8; p++)
                if (x & (0x80 >> p)) {
                    if (p < 4) fan_hi[x] |= 1UL << (24 - 8 * p);
                    else fan_lo[x] |= 1UL << (24 - 8 * (p - 4));
                }
    if (x0 & 7) {  /* off the byte grid: the slow way */
        memset(pens, 0, width);
        for (p = 0; p < (LONG)depth; p++) {
            const UBYTE *row = bm->Planes[p] + y * bm->BytesPerRow;
            UBYTE bit = 1 << p;
            for (x = 0; x < width; x++)
                if (row[(x0 + x) >> 3] & (0x80 >> ((x0 + x) & 7)))
                    pens[x] |= bit;
        }
        return;
    }
    y *= bm->BytesPerRow;  /* now the row's offset in each plane */
    for (x = 0; x < width; x += 8) {  /* pens comes from AllocVec: longs line up */
        ULONG hi = 0, lo = 0;
        for (p = 0; p < (LONG)depth; p++) {
            UBYTE b = bm->Planes[p][y + ((x0 + x) >> 3)];
            hi |= fan_hi[b] << p;
            lo |= fan_lo[b] << p;
        }
        ((ULONG *)(pens + x))[0] = hi;
        ((ULONG *)(pens + x))[1] = lo;
    }
}

/* Chipset screens: pens through the palette, HAM6 and HAM8 decoded along each row. */
static BOOL read_planar(struct Screen *scr, LONG x0, LONG y0, LONG w, LONG h, UBYTE *out)
{
    struct BitMap *bm = scr->RastPort.BitMap, *line = NULL;
    struct RastPort tmp;
    ULONG depth = bm_depth(bm), colours, i;
    ULONG *table;
    UBYTE pal[3 * 256], *pens;
    BOOL ham = (GetVPModeID(&scr->ViewPort) & HAM_KEY) && (depth == 6 || depth == 8);
    LONG y, from = ham ? 0 : x0, width = x0 + w - from;

    if (depth > 8)
        return FALSE;
    colours = 1UL << depth;
    if (colours > (ULONG)scr->ViewPort.ColorMap->Count)
        colours = scr->ViewPort.ColorMap->Count;
    table = AllocVec(colours * 3 * sizeof(ULONG), MEMF_ANY | MEMF_CLEAR);
    pens = AllocVec((width + 15) & ~15, MEMF_ANY);
    if (os39)
        line = AllocBitMap((width + 15) & ~15, 1, depth, 0, NULL);
    if (!table || !pens || (os39 && !line)) {
        FreeVec(table);
        FreeVec(pens);
        if (line)
            FreeBitMap(line);
        return FALSE;
    }
    get_rgb32(scr->ViewPort.ColorMap, 0, colours, table);
    memset(pal, 0, sizeof(pal));
    for (i = 0; i < 3 * colours; i++)
        pal[i] = table[i] >> 24;
    if ((GetVPModeID(&scr->ViewPort) & EXTRAHALFBRITE_KEY) && depth == 6)
        for (i = 3 * 32; i < 3 * 64; i++)  /* EHB: the top 32 are the bottom 32 at half */
            pal[i] = pal[i - 3 * 32] >> 1;
    tmp = scr->RastPort;
    tmp.Layer = NULL;
    tmp.BitMap = line;
    for (y = 0; y < h; y++) {
        UBYTE *dst = out + y * w * 3;
        if (os39)
            ReadPixelLine8(&scr->RastPort, from, y0 + y, width, pens, &tmp);
        else
            pens_by_hand(bm, from, y0 + y, width, depth, pens);
        if (!ham) {
            for (i = 0; i < (ULONG)w; i++, dst += 3) {
                const UBYTE *c = pal + 3 * pens[i];
                dst[0] = c[0], dst[1] = c[1], dst[2] = c[2];
            }
        } else {
            ham_row(pens, width, depth, pal, dst, x0 - from);
        }
    }
    if (line)
        FreeBitMap(line);
    FreeVec(pens);
    FreeVec(table);
    return TRUE;
}

/* Without cybergraphics.library there are only chipset screens. */
static BOOL is_rtg(struct Screen *scr)
{
    return CyberGfxBase && GetCyberMapAttr(scr->RastPort.BitMap, CYBRMATTR_ISCYBERGFX);
}

/* A graphics card screen of 256 colours, as RGB888 rows. Its pens are read
 * with graphics.library and looked up in the screen's own palette: asked for
 * RGB, or for the pens, some drivers answer from something other than what is
 * on display, and a game comes out in a handful of wrong colours or black.
 * ReadPixelArray8 pads each row to 16 pixels. FALSE when memory is short. */
static BOOL read_lut8(struct Screen *scr, LONG x0, LONG y0, LONG w, LONG h, UBYTE *out)
{
    ULONG colours = scr->ViewPort.ColorMap ? scr->ViewPort.ColorMap->Count : 0;
    LONG pw = (w + 15) & ~15, x, y;
    ULONG *table = AllocVec(256 * 3 * sizeof(ULONG), MEMF_ANY | MEMF_CLEAR);
    UBYTE *pens = AllocVec(pw * h, MEMF_ANY);
    struct BitMap *line = AllocBitMap(pw, 1, 8, 0, NULL);
    struct RastPort temp;
    UBYTE pal[3 * 256];
    BOOL ok = table && pens && line;

    if (ok) {
        if (colours > 256)
            colours = 256;
        if (colours)
            get_rgb32(scr->ViewPort.ColorMap, 0, colours, table);
        temp = scr->RastPort;
        temp.Layer = NULL;
        temp.BitMap = line;
        ReadPixelArray8(&scr->RastPort, x0, y0, x0 + w - 1, y0 + h - 1, pens, &temp);
        for (x = 0; x < 3 * 256; x++)  /* the palette as bytes once, not three shifts a pixel */
            pal[x] = table[x] >> 24;
        for (y = 0; y < h; y++) {
            const UBYTE *p = pens + y * pw;
            UBYTE *o = out + 3 * y * w;
            for (x = 0; x < w; x++, o += 3) {
                const UBYTE *c = pal + 3 * p[x];
                o[0] = c[0];
                o[1] = c[1];
                o[2] = c[2];
            }
        }
    }
    if (line)
        FreeBitMap(line);
    FreeVec(pens);
    FreeVec(table);
    return ok;
}

/* Any screen, as RGB888 rows of w pixels. Callers hold LockIBase. */
static void read_rgb(struct Screen *scr, LONG x0, LONG y0, LONG w, LONG h, UBYTE *out)
{
    if (is_rtg(scr) || !read_planar(scr, x0, y0, w, h, out)) {
        if (!CyberGfxBase)
            memset(out, 0, w * h * 3);  /* deeper than 8 planes, nothing to read it with */
        else if (!(os39 && is_rtg(scr) && GetCyberMapAttr(scr->RastPort.BitMap, CYBRMATTR_BPPIX) == 1 &&
                   read_lut8(scr, x0, y0, w, h, out)))
            ReadPixelArray(out, 0, 0, w * 3, &scr->RastPort, x0, y0, w, h, RECTFMT_RGB);
    }
}

/* ---- graphics card screens, read directly ------------------------------- */

/* ReadPixelArray(RECTFMT_RGB), the split into planes and the compare with ref
 * touch every pixel three times, whether it changed or not: most of a look at
 * a big screen went there. So with memory to spare amigentd keeps a copy of
 * the card's pixels as they are, in the card's own format. A look then moves
 * a row of pixels into a small buffer and compares it with the copy, long by
 * long; only a tile that differs is converted into cur.
 *
 * cur always comes from the copy and never from a second look at the card, so
 * the two cannot disagree: rawv[] is 1 for a tile whose cur was made from its
 * copy, and anything else that writes cur has to clear it (raw_forget()).
 * Screens of 256 colours or less, screens that are not plain memory, unknown
 * formats and AmigaOS 4 are read the old way. */
static UBYTE *raw, *raw_line_mem, *raw_line, *rawv;
static LONG raw_bpr, raw_bpp, raw_fmt = -1;
static LONG raw_lines = 8;      /* rows read under one lock, see raw_rows() */
static ULONG raw_refused;       /* now_ms() when there was no memory for the copy; 0 for never */
static BOOL raw_live;           /* the last tiles were read this way */
static BOOL raw_burst;          /* MOVE16 from the card: Emu68 only */
#define RAW_RESERVE (4L << 20)  /* the copy leaves this much memory free */
#define RAW_LOCK_MS 3           /* the card is held about this long at most */
#define RAW_TILES 64            /* tiles of one row compared in one go */

#define PIX_RGB15 1
#define PIX_BGR15 2
#define PIX_RGB15PC 3
#define PIX_BGR15PC 4
#define PIX_RGB16 5
#define PIX_BGR16 6
#define PIX_RGB16PC 7
#define PIX_BGR16PC 8
#define PIX_RGB24 9
#define PIX_BGR24 10
#define PIX_ARGB32 11
#define PIX_BGRA32 12
#define PIX_RGBA32 13

/* Bytes a pixel of a cybergraphics pixel format, 0 for one we don't convert. */
static LONG raw_size(ULONG fmt)
{
    return fmt < PIX_RGB15 || fmt > PIX_RGBA32 ? 0 : fmt <= PIX_BGR16PC ? 2 : fmt <= PIX_BGR24 ? 3 : 4;
}

/* Where red, green and blue are in a pixel of 3 or 4 bytes. */
static const UBYTE raw_at[5][3] = {{0, 1, 2}, {2, 1, 0}, {1, 2, 3}, {2, 1, 0}, {0, 1, 2}};

/* n pixels of 15 or 16 bits as RGB888, the low bits 0 as ReadPixelArray leaves them. */
static void raw_rgb16(LONG fmt, const UBYTE *src, UBYTE *dst, LONG n)
{
    LONG hi = fmt == PIX_RGB15PC || fmt == PIX_BGR15PC || fmt == PIX_RGB16PC || fmt == PIX_BGR16PC;
    LONG r = fmt & 1 ? 0 : 2, b = 2 - r;  /* RGB formats are the odd ones */
    BOOL six = fmt >= PIX_RGB16;
    ULONG v;

    for (; n > 0; n--, src += 2, dst += 3) {
        v = (ULONG)src[hi] << 8 | src[1 - hi];
        dst[b] = (UBYTE)(v << 3);
        if (six) {
            dst[1] = (UBYTE)(v >> 3 & 0xFC);
            dst[r] = (UBYTE)(v >> 8 & 0xF8);
        } else {
            dst[1] = (UBYTE)(v >> 2 & 0xF8);
            dst[r] = (UBYTE)(v >> 7 & 0xF8);
        }
    }
}

/* n pixels of 3 or 4 bytes into the planes of a full colour picture. */
static void raw_split(const UBYTE *src, LONG size, const UBYTE *at, UBYTE *r, LONG plane, LONG n)
{
    UBYTE *g = r + plane, *b = g + plane, *end = r + n;
    const UBYTE *sr = src + at[0], *sg = src + at[1], *sb = src + at[2];

    for (; r < end; sr += size, sg += size, sb += size) {
        *r++ = *sr;
        *g++ = *sg;
        *b++ = *sb;
    }
}

/* And as RGB332. */
static void raw_332(const UBYTE *src, LONG size, const UBYTE *at, UBYTE *dst, LONG n)
{
    const UBYTE *r = to332_at, *g = r + 256, *b = r + 512;
    const UBYTE *sr = src + at[0], *sg = src + at[1], *sb = src + at[2];
    UBYTE *end = dst + n;

    for (; dst < end; sr += size, sg += size, sb += size)
        *dst++ = r[*sr] | g[*sg] | b[*sb];
}

/* One row of a tile from the copy into cur. */
static void raw_convert(LONG fmt, const UBYTE *src, UBYTE *dst, LONG n)
{
    LONG size = raw_size(fmt);

    if (size == 2) {
        UBYTE px[3 * TILE];
        raw_rgb16(fmt, src, px, n);
        if (pix == 1)
            rgb_to_332(px, dst, n);
        else
            rgb_split(px, dst, ref_w * ref_h, n);
    } else if (pix == 1)
        raw_332(src, size, raw_at[fmt - PIX_RGB24], dst, n);
    else
        raw_split(src, size, raw_at[fmt - PIX_RGB24], dst, ref_w * ref_h, n);
}

/* Do n bytes differ? Both long aligned. Eight longs a turn and no way out
 * before the end: rows are nearly always equal, and a second branch a turn
 * doubled the time under Emu68. */
static BOOL bytes_differ(const UBYTE *x, const UBYTE *y, LONG n)
{
    const ULONG *a = (const ULONG *)x, *b = (const ULONG *)y;
    ULONG d = 0;

    for (; n >= 32; n -= 32, a += 8, b += 8)
        d |= (a[0] ^ b[0]) | (a[1] ^ b[1]) | (a[2] ^ b[2]) | (a[3] ^ b[3]) |
             (a[4] ^ b[4]) | (a[5] ^ b[5]) | (a[6] ^ b[6]) | (a[7] ^ b[7]);
    for (; n >= 4; n -= 4)
        d |= *a++ ^ *b++;
    for (x = (const UBYTE *)a, y = (const UBYTE *)b; n > 0; n--)
        d |= *x++ ^ *y++;
    return d != 0;
}

/* n times 32 bytes, n > 0, n < 32768. From a graphics card MOVEM is three
 * times as fast as single longs under Emu68 and no slower elsewhere; MOVE16
 * is faster still, but real boards do not all take a burst, so only there. */
#if defined(__VBCC__) && !defined(__amigaos4__)
void copy_movem(__reg("a0") const UBYTE *src, __reg("a1") UBYTE *dst, __reg("d0") LONG n) =
    "\tmovem.l\td2-d7/a2,-(sp)\n\tsubq.w\t#1,d0\n"
    "\tmovem.l\t(a0)+,d1-d7/a2\n\tmovem.l\td1-d7/a2,(a1)\n\tlea\t32(a1),a1\n\tdbra\td0,*-12\n"
    "\tmovem.l\t(sp)+,d2-d7/a2";
void copy_move16(__reg("a0") const UBYTE *src, __reg("a1") UBYTE *dst, __reg("d0") LONG n) =
    "\tsubq.w\t#1,d0\n\tdc.w\t$F620,$9000,$F620,$9000\n\tdbra\td0,*-8";  /* move16 (a0)+,(a1)+ twice */
#else
static void copy_movem(const UBYTE *src, UBYTE *dst, LONG n)
{
    const ULONG *s = (const ULONG *)src;
    ULONG *d = (ULONG *)dst;

    for (; n > 0; n--, s += 8, d += 8) {
        d[0] = s[0], d[1] = s[1], d[2] = s[2], d[3] = s[3];
        d[4] = s[4], d[5] = s[5], d[6] = s[6], d[7] = s[7];
    }
}
#define copy_move16 copy_movem
#endif

/* n bytes of the card at src, which is even, to dst, which is on a line of 16. */
static void raw_fetch(const UBYTE *src, UBYTE *dst, LONG n)
{
    LONG blocks = n >> 5;

    if (blocks) {
        if (raw_burst && !((ULONG)src & 15))
            copy_move16(src, dst, blocks);
        else
            copy_movem(src, dst, blocks);
        src += blocks << 5, dst += blocks << 5;
    }
    for (n &= 31; n >= 4; n -= 4, src += 4, dst += 4)
        *(ULONG *)dst = *(const ULONG *)src;
    while (n-- > 0)
        *dst++ = *src++;
}

static BOOL differs(LONG x, LONG y, LONG tw, LONG th);

static void raw_free(void)
{
    FreeVec(raw);
    FreeVec(raw_line_mem);
    FreeVec(rawv);
    raw = raw_line_mem = raw_line = rawv = NULL;
    raw_fmt = -1;
    raw_live = FALSE;
}

/* cur was written by someone else, or will be: the copy no longer vouches for it. */
static void raw_forget(void)
{
    if (rawv)
        memset(rawv, 0, cols * rows);
}

/* The copy for pixels of fmt, ref_w by ref_h; FALSE without memory to spare. */
static BOOL raw_fit(LONG fmt)
{
    LONG size = raw_size(fmt), bpr = (ref_w * size + 3) & ~3;
    ULONG need = (ULONG)bpr * ref_h;

    if (raw && fmt == raw_fmt)
        return TRUE;
    if (raw && size == raw_bpp) {  /* same size, other order: nothing in it counts */
        raw_fmt = fmt;
        raw_forget();
        return TRUE;
    }
    if (raw_refused && now_ms() - raw_refused < TC_RETRY_MS)
        return FALSE;
    raw_free();
    raw_refused = 0;
    if (AvailMem(MEMF_ANY | MEMF_LARGEST) > need && AvailMem(MEMF_ANY) > 2 * need + RAW_RESERVE) {
        raw = AllocVec(need, MEMF_ANY);
        raw_line_mem = AllocVec(bpr + 16, MEMF_ANY);
        rawv = AllocVec(cols * rows, MEMF_ANY | MEMF_CLEAR);
    }
    if (!raw || !raw_line_mem || !rawv) {
        raw_free();
        raw_refused = now_ms();
        return FALSE;
    }
    raw_line = (UBYTE *)(((ULONG)raw_line_mem + 15) & ~15UL);
    raw_bpr = bpr;
    raw_bpp = size;
    raw_fmt = fmt;
    return TRUE;
}

#ifndef LBMI_BASEADDRESS
#define LBMI_PIXFMT 0x84001004
#define LBMI_BYTESPERPIX 0x84001005
#define LBMI_BYTESPERROW 0x84001006
#define LBMI_BASEADDRESS 0x84001007
#endif
#ifndef CYBRMATTR_PIXFMT
#define CYBRMATTR_PIXFMT 0x80000004
#endif
#ifndef CYBRMATTR_ISLINEARMEM
#define CYBRMATTR_ISLINEARMEM 0x80000009
#endif

/* The card's pixels of rows y0..y0+th, tiles tx0..tx1, against the copy and
 * into it; dirty[] gets 1 for each tile that differs. FALSE when the card
 * would not say where they are. Nothing but memory is touched while the
 * bitmap is locked, and not for longer than RAW_LOCK_MS or so: a slow bus
 * gets fewer rows a lock. */
static BOOL raw_rows(struct BitMap *bm, LONG y0, LONG th, LONG tx0, LONG tx1, UBYTE *dirty)
{
    LONG x0 = tx0 * TILE, x1 = (tx1 + 1) * TILE < ref_w ? (tx1 + 1) * TILE : ref_w;
    LONG n = (x1 - x0) * raw_bpp, step = TILE * raw_bpp, y = y0, end, tx, at, left;
    UBYTE *old = raw + y0 * raw_bpr + x0 * raw_bpp;

    while (y < y0 + th) {
        ULONG base = 0, bpr = 0, fmt = ~0UL, size = 0, took;
        struct TagItem tags[5];
        const UBYTE *src;
        APTR lock;

        tags[0].ti_Tag = LBMI_BASEADDRESS, tags[0].ti_Data = (ULONG)&base;
        tags[1].ti_Tag = LBMI_BYTESPERROW, tags[1].ti_Data = (ULONG)&bpr;
        tags[2].ti_Tag = LBMI_PIXFMT, tags[2].ti_Data = (ULONG)&fmt;
        tags[3].ti_Tag = LBMI_BYTESPERPIX, tags[3].ti_Data = (ULONG)&size;
        tags[4].ti_Tag = TAG_DONE;
        took = tick();
        if (!(lock = LockBitMapTagList(bm, tags)))
            return FALSE;
        if (!base || (base & 1) || (bpr & 1) || fmt != (ULONG)raw_fmt || size != (ULONG)raw_bpp ||
            bpr < (ULONG)(ref_w * raw_bpp)) {
            UnLockBitMap(lock);
            return FALSE;
        }
        src = (const UBYTE *)base + y * bpr + x0 * raw_bpp;
        end = y + raw_lines < y0 + th ? y + raw_lines : y0 + th;
        left = end - y;
        for (; y < end; y++, src += bpr, old += raw_bpr) {
            raw_fetch(src, raw_line, n);
            if (!bytes_differ(raw_line, old, n))
                continue;
            for (tx = tx0, at = 0; tx <= tx1; tx++, at += step)
                if (!dirty[tx - tx0] && bytes_differ(raw_line + at, old + at, at + step < n ? step : n - at))
                    dirty[tx - tx0] = 1;
            memcpy(old, raw_line, n);
        }
        UnLockBitMap(lock);
        took = (tick() - took) / (tick_khz ? tick_khz : 1);
        if (took > RAW_LOCK_MS && raw_lines > 2)
            raw_lines >>= 1;
        else if (took < RAW_LOCK_MS - 1 && left == raw_lines && raw_lines < TILE)
            raw_lines <<= 1;
    }
    return TRUE;
}

/* read_tiles() for a card's screen that is plain memory: FALSE when this one
 * has to go the old way. Tiles that did not change keep cur, and with it what
 * valid[] says about them. */
static BOOL raw_read(struct Screen *scr, LONG ty, LONG tx0, LONG tx1)
{
    struct BitMap *bm = scr->RastPort.BitMap;
    LONG y0 = ty * TILE, th = ref_h - y0 < TILE ? ref_h - y0 : TILE, tx, y;
    ULONG fmt;
    UBYTE dirty[RAW_TILES], *known = rawv;

    if (os4_here() || !is_rtg(scr) || !GetCyberMapAttr(bm, CYBRMATTR_ISLINEARMEM))
        return FALSE;
    fmt = GetCyberMapAttr(bm, CYBRMATTR_PIXFMT);
    if (!raw_size(fmt) || GetCyberMapAttr(bm, CYBRMATTR_BPPIX) != (ULONG)raw_size(fmt) || !raw_fit(fmt))
        return FALSE;
    for (; tx0 <= tx1; tx0 += RAW_TILES) {
        LONG last = tx0 + RAW_TILES - 1 < tx1 ? tx0 + RAW_TILES - 1 : tx1;

        known = rawv + ty * cols;
        memset(dirty, 0, sizeof(dirty));
        if (!raw_rows(bm, y0, th, tx0, last, dirty)) {
            /* Rows already in the copy may not be in cur. */
            memset(known + tx0, 0, tx1 - tx0 + 1);
            return FALSE;
        }
        for (tx = tx0; tx <= last; tx++) {
            LONG x = tx * TILE, tw = x + TILE < ref_w ? TILE : ref_w - x;
            UBYTE *v = valid + ty * cols + tx;

            if (known[tx] && !dirty[tx - tx0])
                continue;
            for (y = y0; y < y0 + th; y++)
                raw_convert(fmt, raw + y * raw_bpr + x * raw_bpp, cur + y * ref_w + x, tw);
            known[tx] = 1;
            if (differs(x, y0, tw, th))
                *v |= DIFF;
            else
                *v &= ~DIFF;
        }
    }
    return TRUE;
}

/* ---- ZZ9000 ------------------------------------------------------------- */

/* A ZZ9000 keeps its graphics card screen in the card's memory, so every read
 * of it crosses the Zorro bus: a 1280x720 Workbench took a 68060 over a second
 * to look at, changed or not. The ARM on the card has a console encoder
 * (zz9k.library, service 0x8200, written for AmiNetXDuo's web console) that
 * compares the screen with what it told its client last time and answers with
 * the tiles that changed: PackBits, XOR with the old tile, or a scroll. amigentd
 * keeps what it was told in mirror, at one or two bytes a pixel, and puts what
 * changed into cur. A quiet screen then costs a few calls to the card instead
 * of reading it. On anything unexpected the screen is read the usual way and
 * the next pass asks the card for the whole picture again.
 *
 * The encoder serves one client at a time. If AmiNetXDuo's console takes it,
 * the next answer is a whole picture, which this handles like any other. */

struct Library *ZZ9KBase;

#define ZZ_SERVICE 0x8200UL  /* the console encoder, and its one opcode */
#define ZZ_CODEC 0x0600UL    /* the codec service; its first opcode inflates */
#define ZZ_CODEC_ZLIB (1UL << 17)  /* service flag: zlib streams */
#define ZZ_ZLIB 2            /* ZZ9K_COMPRESSION_ZLIB */
#define ZZ_EXPECT_END 1      /* decompress flag: the input is the whole stream */
#define ZZ_FB_HANDLE 0x80000000UL  /* ZZ9K_SURFACE_HANDLE_FRAMEBUFFER: whatever the card shows */
#define ZZ_SURF_INDEX8 4     /* SDK surface formats */
#define ZZ_SURF_BGRA8888 7
#define ZZ_RFB_CLUT8 1       /* encoder formats */
#define ZZ_RFB_RGB565 2
#define ZZ_TILE_W 32         /* encoder tile: bytes */
#define ZZ_TILE_H 16         /* rows */
#define ZZ_ENC_FLAGS 0x7FUL  /* PackBits, XOR, changed planes, best of, scroll, only after a busy frame, runs of 2 */
#define ZZ_RESET 1           /* request flag: start from black */
#define ZZ_KEYFRAME 1        /* answer flag: this started from black */
#define ZZ_DEFLATED 1        /* message flag: the ops are zlib */
#define ZZ_OK 0              /* ZZ9K_STATUS_OK */
#define ZZ_QUEUED 1          /* ZZ9K_STATUS_QUEUED */
#define ZZ_WAIT_MS 2000      /* an answer later than this: the card is left alone */
#define ZZ_GIVE_UP 3         /* failed passes in a row before the card is left alone */
#define ZZ_SHARE_MS 30000    /* another client of the encoder twice this close: leave it the card this long */
#define ZZ_BAND 15           /* tile rows a call at most: every call holds up the card's other work */

/* zz9k.library's own structures, from the ZZ9000 SDK's zz9k/host.h, abi.h and
 * library.h. */
struct zz_entry {
    ULONG request_id;
    UWORD opcode, status, flags, payload_len;
    ULONG user_cookie;
    UBYTE payload[48];
};
struct zz_shared {
    ULONG handle;
    APTR data;
    ULONG length;
};
struct zz_surface {
    ULONG handle, arm_addr;
    APTR data;
    ULONG width, height, pitch, format, flags, length;
};
struct zz_service {
    ULONG service_id, version, caps, flags, opcode_base, opcode_count, max_inline;
    char name[22];
};
struct zz_async {
    struct Message message;
    struct zz_entry request, reply;
    ULONG request_id;
    LONG status;
    UBYTE completed, queued;
    APTR callback, user_data;
    struct MsgPort *reply_port;
    APTR next;
    UBYTE spare[16];  /* room, should the library's alignment differ from ours */
};

#if defined(__amigaos4__)
/* No ZZ9000 under AmigaOS 4: zz9k.library never opens, these never run. */
#define ZZ9KQueryService(id, info) ((void)(id), (void)(info), -1L)
#define ZZ9KAllocShared(length, align, flags, buf) ((void)(buf), -1L)
#define ZZ9KFreeShared(handle) ((void)(handle), -1L)
#define ZZ9KMapFramebufferSurface(surface) ((void)(surface), -1L)
#define ZZ9KCallAsyncMsg(async, req, port) ((void)(async), -1L)
#define ZZ9KCancelAsync(async) ((void)(async), -1L)
#elif defined(__VBCC__)
LONG __ZZ9KQueryService(__reg("a6") struct Library *, __reg("d0") ULONG id,
                        __reg("a0") struct zz_service *info) = "\tjsr\t-36(a6)";
LONG __ZZ9KAllocShared(__reg("a6") struct Library *, __reg("d0") ULONG length, __reg("d1") ULONG align,
                       __reg("d2") ULONG flags, __reg("a0") struct zz_shared *buf) = "\tjsr\t-72(a6)";
LONG __ZZ9KFreeShared(__reg("a6") struct Library *, __reg("d0") ULONG handle) = "\tjsr\t-78(a6)";
LONG __ZZ9KMapFramebufferSurface(__reg("a6") struct Library *,
                                 __reg("a0") struct zz_surface *surface) = "\tjsr\t-114(a6)";
LONG __ZZ9KCallAsyncMsg(__reg("a6") struct Library *, __reg("a0") struct zz_async *async,
                        __reg("a1") struct zz_entry *req, __reg("a2") struct MsgPort *port) = "\tjsr\t-132(a6)";
LONG __ZZ9KCancelAsync(__reg("a6") struct Library *, __reg("a0") struct zz_async *async) = "\tjsr\t-144(a6)";
#define ZZ9KQueryService(id, info) __ZZ9KQueryService(ZZ9KBase, (id), (info))
#define ZZ9KAllocShared(length, align, flags, buf) __ZZ9KAllocShared(ZZ9KBase, (length), (align), (flags), (buf))
#define ZZ9KFreeShared(handle) __ZZ9KFreeShared(ZZ9KBase, (handle))
#define ZZ9KMapFramebufferSurface(surface) __ZZ9KMapFramebufferSurface(ZZ9KBase, (surface))
#define ZZ9KCallAsyncMsg(async, req, port) __ZZ9KCallAsyncMsg(ZZ9KBase, (async), (req), (port))
#define ZZ9KCancelAsync(async) __ZZ9KCancelAsync(ZZ9KBase, (async))
#else
#define ZZ9KQueryService(id, info) LP2(36, LONG, ZZ9KQueryService, ULONG, (id), d0, \
    struct zz_service *, (info), a0, struct Library *, ZZ9KBase)
#define ZZ9KAllocShared(length, align, flags, buf) LP4(72, LONG, ZZ9KAllocShared, ULONG, (length), d0, \
    ULONG, (align), d1, ULONG, (flags), d2, struct zz_shared *, (buf), a0, struct Library *, ZZ9KBase)
#define ZZ9KFreeShared(handle) LP1(78, LONG, ZZ9KFreeShared, ULONG, (handle), d0, struct Library *, ZZ9KBase)
#define ZZ9KMapFramebufferSurface(surface) LP1(114, LONG, ZZ9KMapFramebufferSurface, \
    struct zz_surface *, (surface), a0, struct Library *, ZZ9KBase)
#define ZZ9KCallAsyncMsg(async, req, port) LP3(132, LONG, ZZ9KCallAsyncMsg, struct zz_async *, (async), a0, \
    struct zz_entry *, (req), a1, struct MsgPort *, (port), a2, struct Library *, ZZ9KBase)
#define ZZ9KCancelAsync(async) LP1(144, LONG, ZZ9KCancelAsync, struct zz_async *, (async), a0, \
    struct Library *, ZZ9KBase)
#endif

static struct {
    struct zz_shared out;   /* where the card writes its answer; handle 0 when there is none */
    struct zz_shared plain; /* and inflates it */
    struct zz_async async;  /* the request in flight */
    UBYTE *mirror;          /* the screen as the card told it: rows of bpr bytes */
    UBYTE *ops;             /* an answer copied out */
    UBYTE *tile;            /* one tile unpacked */
    ULONG *table;           /* CLUT8: the palette as RGB32 */
    ULONG cap;              /* bytes in out, plain and ops */
    UWORD w, h, bpr, tiles_x, tiles_y, band, seq;
    UBYTE format, bpp;      /* encoder format and its bytes a pixel */
    BOOL reset;             /* the next pass starts from black */
    BOOL live;              /* this look's tiles come from the card */
    BOOL shown;             /* the last look at the screen went through the card, for SYSINFO */
    struct Screen *scr;     /* the screen the last pass looked at */
    UBYTE fails;
    ULONG foreign_ms;       /* when another client of the encoder last took a turn */
    ULONG off_until;        /* the card is left to it until then; 0 for not */
    ULONG ms;               /* when the last good pass started; 0 for none */
    UBYTE pal[256];         /* CLUT8: each pen as RGB332 */
    UBYTE *lut;             /* RGB565 to RGB332, 64 KB */
    UBYTE *cur;             /* the cur the mirror was put into; NULL once anything else wrote there */
} zz;

static ULONG zz_get16(const UBYTE *p) { return (ULONG)p[0] << 8 | p[1]; }
static ULONG zz_get32(const UBYTE *p) { return zz_get16(p) << 16 | zz_get16(p + 2); }

/* zz9k.library and a firmware with the console encoder and zlib, or nothing. */
static void zz_open(void)
{
    struct zz_service s, c;
    ULONG i;

    if (!CyberGfxBase || !(ZZ9KBase = OpenLibrary("zz9k.library", 2)))
        return;
    memset(&s, 0, sizeof(s));
    memset(&c, 0, sizeof(c));
    if (ZZ9KQueryService(ZZ_SERVICE, &s) || s.opcode_base != ZZ_SERVICE || !s.opcode_count ||
        ZZ9KQueryService(ZZ_CODEC, &c) || !(c.flags & ZZ_CODEC_ZLIB) ||
        !(zz.lut = AllocVec(0x10000, MEMF_ANY))) {
        CloseLibrary(ZZ9KBase);
        ZZ9KBase = NULL;
        return;
    }
    for (i = 0; i < 0x10000; i++)  /* rgb332() of the RGB888 the card made the RGB565 of */
        zz.lut[i] = rgb332((i >> 11) * 255 / 31, (i >> 5 & 63) * 255 / 63, (i & 31) * 255 / 31);
}

/* Buffers for another geometry: all gone. */
static void zz_free(void)
{
    if (zz.out.handle)
        ZZ9KFreeShared(zz.out.handle);
    if (zz.plain.handle)
        ZZ9KFreeShared(zz.plain.handle);
    FreeVec(zz.mirror);
    FreeVec(zz.ops);
    FreeVec(zz.tile);
    FreeVec(zz.table);
    zz.out.handle = zz.plain.handle = 0;
    zz.mirror = zz.ops = zz.tile = NULL;
    zz.table = NULL;
    zz.w = zz.h = 0;
}

static void zz_close(void)
{
    if (ZZ9KBase) {
        zz_free();
        FreeVec(zz.lut);
        CloseLibrary(ZZ9KBase);
        ZZ9KBase = NULL;
    }
}

/* One request to the card. The answer comes through the card's interrupt: the
 * library's own wait polls once a tick, which put 30 ms on every call. FALSE on
 * an error; after ZZ_WAIT_MS without an answer the card is left alone for good,
 * its buffers and the port kept, since the answer may still come. */
static BOOL zz_call(struct zz_entry *req, struct zz_entry *reply)
{
    struct MsgPort *port = CreateMsgPort();
    BOOL got = FALSE;

    if (!port)
        return FALSE;
    memset(&zz.async, 0, sizeof(zz.async));
    if (ZZ9KCallAsyncMsg(&zz.async, req, port) != ZZ_QUEUED) {
        DeleteMsgPort(port);
        return FALSE;
    }
    while (!(got = GetMsg(port) != NULL) && wait_ms(ZZ_WAIT_MS, 1UL << port->mp_SigBit))
        ;
    if (!got) {
        ZZ9KCancelAsync(&zz.async);
        zz.fails = ZZ_GIVE_UP;
        return FALSE;
    }
    DeleteMsgPort(port);
    *reply = zz.async.reply;
    return zz.async.status == 0;
}

static void zz_request(struct zz_entry *req, ULONG opcode)
{
    memset(req, 0, sizeof(*req));
    req->opcode = opcode;
    req->payload_len = 48;
}

/* Is the card showing scr, in a format the encoder serves? Then the buffers fit
 * it. A new geometry starts a new session on the card, from black. */
static BOOL zz_fit(struct Screen *scr)
{
    struct zz_surface fb;
    struct TagItem tags[2];
    ULONG base = 0, bpr, size = 0;
    APTR lock;
    UBYTE format, bpp;
    UWORD band;

    if (!is_rtg(scr))
        return FALSE;
    tags[0].ti_Tag = LBMI_BASEADDRESS;
    tags[0].ti_Data = (ULONG)&base;
    tags[1].ti_Tag = TAG_DONE;
    if (!(lock = LockBitMapTagList(scr->RastPort.BitMap, tags)))
        return FALSE;
    UnLockBitMap(lock);
    /* The framebuffer handle names whatever the card shows when it is used. */
    memset(&fb, 0, sizeof(fb));
    if (ZZ9KMapFramebufferSurface(&fb) || !base || (ULONG)fb.data != base ||
        fb.width != (ULONG)scr->Width || fb.height != (ULONG)scr->Height)
        return FALSE;
    if (fb.format == ZZ_SURF_BGRA8888) {  /* the card makes RGB565 of it */
        format = ZZ_RFB_RGB565;
        bpp = 2;
        bpr = fb.width * 2;
    } else if (fb.format == ZZ_SURF_INDEX8) {
        format = ZZ_RFB_CLUT8;
        bpp = 1;
        bpr = fb.pitch;
    } else
        return FALSE;
    if (bpr > 0xFFFF || fb.handle != ZZ_FB_HANDLE)
        return FALSE;
    if (zz.mirror && zz.w == fb.width && zz.h == fb.height && zz.bpr == bpr && zz.format == format)
        return TRUE;
    zz_free();
    zz.tiles_x = (bpr + ZZ_TILE_W - 1) / ZZ_TILE_W;
    zz.tiles_y = (fb.height + ZZ_TILE_H - 1) / ZZ_TILE_H;
    if (!(zz.mirror = AllocVec(bpr * fb.height, MEMF_ANY | MEMF_CLEAR)) ||
        !(zz.tile = AllocVec(ZZ_TILE_W * ZZ_TILE_H, MEMF_ANY)) ||
        !(zz.table = AllocVec(256 * 3 * sizeof(ULONG), MEMF_ANY | MEMF_CLEAR))) {
        zz_free();
        return FALSE;
    }
    /* Bands of tile rows keep each call short, so the card's other work (the
     * network, the blitter) never waits long; fewer rows if memory is short. */
    for (band = ZZ_BAND; band; band /= 2) {
        size = band * zz.tiles_x * (ZZ_TILE_W * ZZ_TILE_H + 6) + 32;  /* every tile raw, plus a scroll */
        if (ZZ9KAllocShared(size, 16, 0, &zz.out) == ZZ_OK)
            break;
        zz.out.handle = 0;  /* refused: fewer rows */
    }
    if (band && ZZ9KAllocShared(size, 16, 0, &zz.plain) != ZZ_OK)
        zz.plain.handle = 0;
    if (!band || !zz.plain.handle || !(zz.ops = AllocVec(size, MEMF_ANY))) {
        zz_free();
        return FALSE;
    }
    zz.cap = size;
    zz.band = band;
    zz.w = fb.width;
    zz.h = fb.height;
    zz.bpr = bpr;
    zz.format = format;
    zz.bpp = bpp;
    zz.reset = TRUE;
    zz.cur = NULL;
    return TRUE;
}

/* Puts the mirror's pixels x..x+w (bytes), rows y..y+h into cur, and marks the
 * tiles there as changed: the next look checks them against ref. */
static void zz_show(ULONG x, ULONG y, ULONG w, ULONG h)
{
    ULONG px0 = x / zz.bpp, px1 = (x + w + zz.bpp - 1) / zz.bpp, r, i, tx, ty, bpr = zz.bpr;
    const UBYTE *m0 = zz.mirror + y * bpr + px0 * zz.bpp, *lut = zz.lut, *pal = zz.pal;
    UBYTE *c0 = cur + y * ref_w + px0;

    if (px1 > zz.w)
        px1 = zz.w;
    if (px0 >= px1)
        return;
    /* Locals throughout: a store through c could change zz.lut for all a
     * compiler knows, and it would load it again for every pixel. */
    for (r = h; r; r--, m0 += bpr, c0 += ref_w) {
        UBYTE *c = c0;
        if (zz.format == ZZ_RFB_RGB565) {
            const UWORD *m = (const UWORD *)m0;
            for (i = px1 - px0; i; i--)
                *c++ = lut[*m++];
        } else {
            const UBYTE *m = m0;
            for (i = px1 - px0; i; i--)
                *c++ = pal[*m++];
        }
    }
    for (ty = y / TILE; ty * TILE < y + h; ty++)
        for (tx = px0 / TILE; tx * TILE < px1; tx++)
            stamp[ty * cols + tx] = 0;
}

/* PackBits of unit 1 or 2 bytes into exactly size bytes; FALSE on bad data. */
static BOOL zz_unpack(const UBYTE *in, ULONG n, UBYTE *out, ULONG size)
{
    const UBYTE *end = in + n;
    UBYTE *o = out, *oend = out + size;
    ULONG unit = zz.bpp, c, k;

    while (in < end) {
        c = *in++;
        if (c < 128) {
            k = (c + 1) * unit;
            if ((ULONG)(end - in) < k || (ULONG)(oend - o) < k)
                return FALSE;
            memcpy(o, in, k);
            in += k;
            o += k;
        } else if (c > 128) {
            k = 257 - c;
            if ((ULONG)(end - in) < unit || (ULONG)(oend - o) < k * unit)
                return FALSE;
            if (unit == 1)
                memset(o, *in, k);
            else {
                UWORD v, *q = (UWORD *)o;  /* o is even: units of 2 */
                memcpy(&v, in, 2);  /* in may be odd */
                for (c = k; c; c--)
                    *q++ = v;
            }
            o += k * unit;
            in += unit;
        }
    }
    return o == oend;
}

/* The ops of one answer into the mirror, and from there into cur. Format: the
 * ZZ9000 firmware's rfb/rfb_encode.h. FALSE on anything malformed. */
static BOOL zz_apply(const UBYTE *p, ULONG n)
{
    const UBYTE *end = p + n;
    ULONG op, x0, w, y0, h, r, idx, top, tw, th, size, code, len;
    LONG dy;
    UBYTE *at;

    while (p < end) {
        op = *p++;
        if (op == 0)  /* the end */
            return p == end;
        if (op == 1) {  /* a scroll: rows y0.. take the rows dy further down */
            if (end - p < 10)
                return FALSE;
            x0 = zz_get16(p);
            w = zz_get16(p + 2);
            y0 = zz_get16(p + 4);
            h = zz_get16(p + 6);
            dy = (WORD)zz_get16(p + 8);
            p += 10;
            if (x0 + w > zz.bpr || y0 + h > zz.h || (LONG)y0 + dy < 0 || (LONG)(y0 + h) + dy > zz.h)
                return FALSE;
            if (dy > 0)
                for (r = 0; r < h; r++)
                    memmove(zz.mirror + (y0 + r) * zz.bpr + x0, zz.mirror + (y0 + r + dy) * zz.bpr + x0, w);
            else
                for (r = h; r; r--)
                    memmove(zz.mirror + (y0 + r - 1) * zz.bpr + x0,
                            zz.mirror + (ULONG)((LONG)(y0 + r - 1) + dy) * zz.bpr + x0, w);
            zz_show(x0, y0, w, h);
        } else if (op == 3) {  /* one tile of a chunky screen */
            if (end - p < 3)
                return FALSE;
            idx = zz_get16(p);
            code = p[2];
            p += 3;
            if (idx / zz.tiles_x >= zz.tiles_y)
                return FALSE;
            x0 = idx % zz.tiles_x * ZZ_TILE_W;
            top = idx / zz.tiles_x * ZZ_TILE_H;
            tw = zz.bpr - x0 < ZZ_TILE_W ? zz.bpr - x0 : ZZ_TILE_W;
            th = zz.h - top < ZZ_TILE_H ? zz.h - top : ZZ_TILE_H;
            size = tw * th;
            at = zz.mirror + top * zz.bpr + x0;
            if (code == 0) {  /* raw */
                if ((ULONG)(end - p) < size)
                    return FALSE;
                for (r = 0; r < th; r++)
                    memcpy(at + r * zz.bpr, p + r * tw, tw);
                p += size;
            } else if (code == 1 || code == 2) {  /* PackBits, of the tile or of its XOR with the old one */
                if (end - p < 2)
                    return FALSE;
                len = zz_get16(p);
                p += 2;
                if ((ULONG)(end - p) < len || !zz_unpack(p, len, zz.tile, size))
                    return FALSE;
                p += len;
                for (r = 0; r < th; r++) {
                    UBYTE *d = at + r * zz.bpr;
                    const UBYTE *s = zz.tile + r * tw;
                    if (code == 1)
                        memcpy(d, s, tw);
                    else if (!(((ULONG)d | tw) & 3))  /* the tile buffer is long aligned */
                        for (len = tw >> 2; len; len--)
                            *(ULONG *)d ^= *(const ULONG *)s, d += 4, s += 4;
                    else
                        for (len = tw; len; len--)
                            *d++ ^= *s++;
                }
            } else
                return FALSE;
            zz_show(x0, top, tw, th);
        } else
            return FALSE;
    }
    return FALSE;  /* no end */
}

/* All of the mirror into cur: after another screen, a new cur or palette. */
static void zz_show_all(void)
{
    zz_show(0, 0, zz.bpr, zz.h);
    zz.cur = cur;
}

/* The card starts over from black: mirror and cur are black, every tile due. */
static void zz_blank(void)
{
    LONG r;

    memset(zz.mirror, 0, zz.bpr * zz.h);
    for (r = 0; r < zz.h; r++)
        memset(cur + r * ref_w, zz.format == ZZ_RFB_RGB565 ? 0 : zz.pal[0], zz.w);
    memset(stamp, 0, cols * rows * sizeof(ULONG));
    zz.cur = cur;
}

/* Another client of the encoder (AmiNetXDuo's web console) had a turn, so the
 * card started over from black for one of us. Twice within ZZ_SHARE_MS: leave
 * it the card for that long instead of both starting over on every look. */
static void zz_foreign(void)
{
    ULONG ms = now_ms();

    if (zz.foreign_ms && ms - zz.foreign_ms < ZZ_SHARE_MS)
        zz.off_until = (ms + ZZ_SHARE_MS) | 1;
    zz.foreign_ms = ms;
}

/* One look at the whole screen through the card. FALSE when the mirror can't
 * be trusted any more. */
static BOOL zz_pass(void)
{
    struct zz_entry req, rep;
    ULONG n;
    UWORD ty, ty1, seq;
    UBYTE head[4];

    for (ty = 0; ty < zz.tiles_y; ty = ty1) {
        ty1 = ty + zz.band < zz.tiles_y ? ty + zz.band : zz.tiles_y;
        zz_request(&req, ZZ_SERVICE);
        be32(req.payload, ZZ_FB_HANDLE);
        be32(req.payload + 4, zz.out.handle);
        be32(req.payload + 8, zz.cap);
        be32(req.payload + 12, ZZ_ENC_FLAGS);
        be16(req.payload + 16, zz.w);
        be16(req.payload + 18, zz.h);
        be16(req.payload + 20, zz.bpr);
        be16(req.payload + 22, ty);
        be16(req.payload + 24, ty1);
        be16(req.payload + 26, !ty && zz.reset ? ZZ_RESET : 0);
        req.payload[30] = zz.bpp * 8;
        req.payload[31] = ZZ_TILE_W;
        req.payload[32] = ZZ_TILE_H;
        req.payload[33] = zz.format;
        if (!zz_call(&req, &rep) || (n = zz_get32(rep.payload)) < 5 || n > zz.cap)
            return FALSE;
        CopyMem(zz.out.data, head, 4);
        if (head[0] != 1)  /* encoder version */
            return FALSE;
        seq = zz_get16(head + 2);
        if (zz_get16(rep.payload + 6) & ZZ_KEYFRAME) {  /* from black, asked for or not */
            if (ty) {  /* the bands before this one would stay black: start over */
                zz_foreign();
                return FALSE;
            }
            if (!zz.reset)
                zz_foreign();
            zz_blank();
            zz.reset = FALSE;
        } else if (zz.reset || seq != (UWORD)(zz.seq + 1)) {
            zz_foreign();
            return FALSE;  /* someone else got an answer in between */
        }
        zz.seq = seq;
        n -= 4;
        if (head[1] & ZZ_DEFLATED) {
            /* The card packs its answer with zlib, for AmiNetXDuo's network.
             * Here it crosses the Zorro bus, faster than a 68k inflates:
             * the card unpacks it again into plain. */
            zz_request(&req, ZZ_CODEC);
            be32(req.payload, zz.out.handle);
            be32(req.payload + 4, 4);
            be32(req.payload + 8, n);
            be32(req.payload + 12, zz.plain.handle);
            be32(req.payload + 20, zz.cap);
            be32(req.payload + 24, ZZ_ZLIB);
            be32(req.payload + 28, ZZ_EXPECT_END);
            if (!zz_call(&req, &rep) || (n = zz_get32(rep.payload + 4)) > zz.cap)
                return FALSE;
            CopyMem(zz.plain.data, zz.ops, n);
        } else
            CopyMem((UBYTE *)zz.out.data + 4, zz.ops, n);
        if (!zz_apply(zz.ops, n))
            return FALSE;
    }
    return TRUE;
}

/* Brings cur up to date through the card when it shows scr; FALSE when the
 * screen has to be read the usual way. Callers hold LockIBase and picture. */
static BOOL zz_sync(struct Screen *scr, BOOL force)
{
    ULONG ms = now_ms(), i;
    struct Screen *last = zz.scr;
    BOOL again;

    /* Until this look goes through the card, the last pass answers for no
     * screen: whatever was read the usual way in between may have changed it. */
    zz.live = zz.shown = FALSE;
    zz.scr = NULL;
    if (pix != 1)  /* the card's encoder speaks RGB332 only: full colour reads the screen */
        return FALSE;
    if (zz.off_until && (LONG)(ms - zz.off_until) < 0)
        return FALSE;
    zz.off_until = 0;
    if (!ZZ9KBase || zz.fails >= ZZ_GIVE_UP || !zz_fit(scr))
        return FALSE;
    if (zz.format == ZZ_RFB_CLUT8) {  /* a new palette changes every pixel and no tile */
        UBYTE pal[256];
        ULONG colours = scr->ViewPort.ColorMap ? scr->ViewPort.ColorMap->Count : 0;
        if (colours > 256)
            colours = 256;
        if (colours)
            get_rgb32(scr->ViewPort.ColorMap, 0, colours, zz.table);
        for (i = 0; i < 256; i++)
            pal[i] = rgb332(zz.table[3 * i] >> 24, zz.table[3 * i + 1] >> 24, zz.table[3 * i + 2] >> 24);
        if (memcmp(pal, zz.pal, 256)) {
            memcpy(zz.pal, pal, 256);
            zz.cur = NULL;
        }
    }
    /* A pass answers for the screen as long as a tile read then would (stale()),
     * and only for the screen it looked at: another one of the same size in
     * front starts over in front(), and so does this. */
    again = force || zz.reset || !zz.ms || scr != last || ms - zz.ms > MAX_AGE_MS ||
            (input_ms && (LONG)(zz.ms - input_ms) < SETTLE_MS);
    if (again) {
        if (!zz_pass()) {
            zz.reset = TRUE;
            zz.ms = 0;
            zz.fails++;
            return FALSE;
        }
        zz.fails = 0;
        zz.ms = ms;
    }
    raw_forget();  /* cur is the card's mirror now */
    raw_live = FALSE;
    if (zz.cur != cur)
        zz_show_all();
    zz.live = zz.shown = TRUE;
    zz.scr = scr;
    return TRUE;
}

/* Does the tile at x, y differ between cur and ref? Each plane of a full
 * colour picture; long words where they line up. */
static BOOL differs(LONG x, LONG y, LONG tw, LONG th)
{
    LONG plane = ref_w * ref_h, p, n, i, at;
    BOOL longs = !(ref_w & 3) && !(tw & 3);

    for (p = 0; p < pix; p++)
        for (n = 0, at = p * plane + y * ref_w + x; n < th; n++, at += ref_w) {
            if (longs) {
                const ULONG *a = (const ULONG *)(ref + at), *b = (const ULONG *)(cur + at);
                for (i = tw >> 2; i > 0; i--)
                    if (*a++ != *b++)
                        return TRUE;
            } else {
                for (i = 0; i < tw; i++)
                    if (ref[at + i] != cur[at + i])
                        return TRUE;
            }
        }
    return FALSE;
}

/* Reads tiles tx0..tx1 of tile row ty from the screen into cur, as RGB332
 * or full colour; through the card, zz_sync() has put them there already. */
static void read_tiles(struct Screen *scr, LONG ty, LONG tx0, LONG tx1)
{
    LONG y0 = ty * TILE, x, n, t0;
    LONG th = ref_h - y0 < TILE ? ref_h - y0 : TILE;
    ULONG ms = now_ms();
    BOOL direct = !zz.live && raw_read(scr, ty, tx0, tx1);

    raw_live = direct;
    if (direct)
        zz.cur = NULL;
    else if (rawv && !zz.live)
        memset(rawv + ty * cols + tx0, 0, tx1 - tx0 + 1);
    for (t0 = tx0; t0 <= tx1 && !zz.live && !direct; t0 += RGB_TILES) {  /* a couple of tiles at a time */
        LONG x0 = t0 * TILE, t1 = t0 + RGB_TILES - 1 < tx1 ? t0 + RGB_TILES - 1 : tx1;
        LONG cw = ((t1 + 1) * TILE < ref_w ? (t1 + 1) * TILE : ref_w) - x0;
        UBYTE *src = rgb;

        read_rgb(scr, x0, y0, cw, th, rgb);
        zz.cur = NULL;  /* cur holds what the card's mirror doesn't */
        for (n = 0; n < th; n++, src += 3 * cw)
            if (pix == 1)
                rgb_to_332(src, cur + (y0 + n) * ref_w + x0, cw);
            else
                rgb_split(src, cur + (y0 + n) * ref_w + x0, ref_w * ref_h, cw);
    }
    for (x = tx0; x <= tx1; x++) {
        UBYTE *v = valid + ty * cols + x;
        /* Through the card, a tile it did not change kept its stamp: still as
         * different from ref as last time, so no compare of 4 KB. */
        if (direct || (zz.live && stamp[ty * cols + x]))
            ;
        else if (differs(x * TILE, y0, (x + 1) * TILE < ref_w ? TILE : ref_w - x * TILE, th))
            *v |= DIFF;
        else
            *v &= ~DIFF;
        stamp[ty * cols + x] = zz.live ? zz.ms : ms;  /* through the card: when it looked */
        if (want[ty * cols + x]) {
            want[ty * cols + x] = 0;
            wanted--;
        }
    }
}

/* Too old to answer from: never read, read before the last input had time to
 * show, or long ago. "Long" is short where a look costs little. An answer to
 * FRAME_WAIT only needs what wait_change() has not read: it looked just now,
 * and whatever changes next it finds in the next wait. */
static BOOL waited;
static LONG frame_tiles;  /* how many the last frame had */

static BOOL stale(LONG t, ULONG ms)
{
    return !stamp[t] || (!waited && ((input_ms && (LONG)(stamp[t] - input_ms) < SETTLE_MS) ||
                                     ms - stamp[t] > (raw_live ? DIRECT_AGE_MS : MAX_AGE_MS)));
}

/* Reading ahead for the next look pays where a look is slow. Straight from the
 * card it would cost the Amiga more than it saves the client, and while a
 * client waits for changes amigentd looks again by itself. */
static BOOL ahead(void)
{
    return !waited && !raw_live;
}

/* Brings the tiles of a region up to date; FALSE without memory. */
static BOOL grab(BOOL force, LONG x0, LONG y0, LONG x1, LONG y1, LONG *w, LONG *h)
{
    struct Screen *scr;
    ULONG lock, ms = now_ms();
    LONG tx, ty, run;

    if (!(scr = front(&lock)))
        return FALSE;
    *w = ref_w;
    *h = ref_h;
    if (x1 > ref_w) x1 = ref_w;
    if (y1 > ref_h) y1 = ref_h;
    /* An empty region (an old client's probe at 0x7FFF,0x7FFF, a paused screen)
     * reads nothing, so it must not start the ZZ9000 encoder either (#83). */
    if (x0 < x1 && y0 < y1)
        zz_sync(scr, force);
    for (ty = y0 / TILE; ty * TILE < y1; ty++) {
        run = -1;
        for (tx = x0 / TILE; tx * TILE < x1; tx++) {
            BOOL old = force || stale(ty * cols + tx, ms);
            if (old && run < 0)
                run = tx;
            if (!old && run >= 0) {
                read_tiles(scr, ty, run, tx - 1);
                run = -1;
            }
        }
        if (run >= 0)
            read_tiles(scr, ty, run, tx - 1);
    }
    UnlockIBase(lock);
    return TRUE;
}

/* One step of background reading: up to eight wanted tiles of one tile row, or
 * through the card all of them. */
static void refresh(void)
{
    struct Screen *scr;
    ULONG lock;
    LONG t, tx0, tx1;

    if (!wanted || !(scr = front(&lock)))
        return;
    zz_sync(scr, TRUE);  /* the reader is there to look again */
    for (t = 0; t < cols * rows; t = t - tx0 + cols) {
        for (; t < cols * rows && !want[t]; t++)
            ;
        if (t == cols * rows)
            break;
        tx0 = t % cols;
        for (tx1 = cols - 1; !want[t - tx0 + tx1]; tx1--)
            ;
        if (tx1 > tx0 + 7 && !zz.live)  /* small steps keep everyone else waiting only briefly */
            tx1 = tx0 + 7;
        read_tiles(scr, t / cols, tx0, tx1);
        if (!zz.live)
            break;
    }
    UnlockIBase(lock);
}

/* Reads ahead at priority -1, a few tiles at a time, whenever a frame asks for it.
 * On Ctrl-E it tells the server once it gets the CPU at PROBE_PRI. */
static void AMIGENT_SAVEDS reader_main(void)
{
    struct Task *me = FindTask(NULL);
    BOOL more;

    while (!reader_quit) {
        ULONG got = Wait(SIGBREAKF_CTRL_C | SIGBREAKF_CTRL_E | SIGBREAKF_CTRL_F);

        if ((got & SIGBREAKF_CTRL_E) && !reader_quit) {
            SetTaskPri(me, PROBE_PRI);
            Signal(server, 1UL << cpu_free);
            SetTaskPri(me, reader_quit ? 2 : -1);
            if (!wanted)
                continue;
        }
        do {
            SetTaskPri(me, 2);
            ObtainSemaphore(&picture);
            refresh();
            more = wanted > 0;
            ReleaseSemaphore(&picture);
            SetTaskPri(me, reader_quit ? 2 : -1);  /* lets the stack and every program go first */
        } while (more && !reader_quit
#ifdef AMIGENT_APOLLO
                 && !audio_hold
#endif
                );
    }
    Forbid();
    Signal(server, 1UL << reader_gone);
}

static void want_region(LONG x0, LONG y0, LONG x1, LONG y1)
{
    LONG tx, ty;

    for (ty = y0 / TILE; ty * TILE < y1; ty++)
        for (tx = x0 / TILE; tx * TILE < x1; tx++)
            if (!want[ty * cols + tx]) {
                want[ty * cols + tx] = 1;
                wanted++;
            }
}

static void clear_marks(void)
{
    LONG i;

    for (i = 0; i < cols * rows; i++)
        valid[i] &= ~SEND;
}

/* Runs of (length-1, colour) across the whole tile; raw if that is not smaller. */
static LONG pack(LONG tx, LONG ty, LONG tw, LONG th, UBYTE *dst)
{
    LONG size = tw * th, n = 0, y, x, run = 0;
    UBYTE colour = 0;

    for (y = 0; y < th && n < size; y++) {
        const UBYTE *row = cur + (ty + y) * ref_w + tx;
        for (x = 0; x < tw; x++) {
            if (run && (row[x] != colour || run == 256)) {
                dst[n++] = run - 1;
                dst[n++] = colour;
                run = 0;
            }
            colour = row[x];
            run++;
        }
    }
    if (run && n < size) {
        dst[n++] = run - 1;
        dst[n++] = colour;
    }
    if (n < size)
        return n;
    for (y = 0; y < th; y++)
        memcpy(dst + y * tw, cur + (ty + y) * ref_w + tx, tw);
    return size;
}

static BOOL frame_locked(BOOL force, LONG x, LONG y, LONG w, LONG h);

static BOOL frame(BOOL force, LONG x, LONG y, LONG w, LONG h)
{
    BOOL ok;

    ObtainSemaphore(&picture);
    ok = frame_locked(force, x, y, w, h);
    ReleaseSemaphore(&picture);
    if (wanted)
        Signal(reader, SIGBREAKF_CTRL_F);
    return ok;
}

static BOOL frame_locked(BOOL force, LONG x, LONG y, LONG w, LONG h)
{
    LONG sw, sh, x1, y1, tx, ty, count = 0;
    UBYTE head[4];

    x1 = w ? x + w : 0x7FFF;
    y1 = h ? y + h : 0x7FFF;
    if (!grab(force, x, y, x1, y1, &sw, &sh)) {
        be32(head, 0);
        return put(head, 4) && flush();
    }
    if (x1 > sw) x1 = sw;
    if (y1 > sh) y1 = sh;
    if (ahead())
        want_region(x, y, x1, y1);  /* read again after the reply, for the next look */
    for (ty = y / TILE; ty * TILE < y1; ty++) {
        for (tx = x / TILE; tx * TILE < x1; tx++) {
            UBYTE *v = valid + ty * cols + tx;
            if (force || !(*v & 1) || (*v & DIFF)) {
                *v |= SEND;
                count++;
            }
        }
    }
    /* The reference stays some client's exact picture only if that client keeps
     * getting the changes, or starts over with everything. */
    if (count)
        owner = force || (client_id && owner == client_id) ? client_id : 0;
    frame_tiles = count;
    be32(head, count);
    if (!put(head, 4))
        return FALSE;
    for (ty = y / TILE; count && ty * TILE < y1; ty++) {
        for (tx = x / TILE; tx * TILE < x1; tx++) {
            LONG px = tx * TILE, py = ty * TILE;
            LONG tw = sw - px < TILE ? sw - px : TILE;
            LONG th = sh - py < TILE ? sh - py : TILE;
            UBYTE *v = valid + ty * cols + tx;
            LONG size, at;

            if (!(*v & SEND))
                continue;
            /* Counted as sent before it is, so an aborted frame leaves no marks. */
            *v = 1;  /* ref is about to equal cur */
            count--;
            size = pack(px, py, tw, th, tile_buf + 12);
            be16(tile_buf, px);
            be16(tile_buf + 2, py);
            be16(tile_buf + 4, tw);
            be16(tile_buf + 6, th);
            be32(tile_buf + 8, size);
            for (at = py * ref_w + px; at < (py + th) * ref_w; at += ref_w)
                memcpy(ref + at, cur + at, tw);
            if (!put(tile_buf, 12 + size)) {
                clear_marks();
                return FALSE;
            }
        }
    }
    return flush();
}

/* ---- planar frames ---------------------------------------------------- */

/* Chipset screens, the bitplanes as they are: no c2p, no palette lookups, no
 * RGB332. Change detection is a compare of the plane bytes against what the
 * client already has, so a quiet screen costs one pass over chip RAM and the
 * reader can sleep. The client gets 1..8 bits a pixel and does the c2p itself;
 * a PC has cycles to burn, a 7 MHz 68000 has not.
 *
 * pref: the planes as the client has them, pcur: the planes as just read, both
 * [plane][row][pbpr]. pvalid: one byte a tile, set once the client has it. */
static UBYTE *pref, *pcur, *pvalid, *porder;
static UBYTE *plo, *phi;  /* behind pvalid, one byte a tile each. With DIFF: the first and last row of pixels that moved on from pref */
static LONG pw, ph, pbpr, pdepth, pcols, prows;
static LONG pplane;  /* ph * pbpr: a 68000 multiplies longs in 300 cycles */
static struct BitMap *pbm;
static ULONG powner, pconn, conn_serial;  /* pref belongs to: CLIENT id, connection */
static UBYTE ppal[3 * 256];
static LONG pcolours = -1;
static UBYTE pflags;  /* of the last frame, without the palette's */
static ULONG prgb[3 * 256];
/* ULONG backed: the XOR and the row copies go a long at a time, and a 68000
 * takes an odd address as a personal insult. PackBits of noise is a byte in
 * 128 longer than the tile, a scrolled delta two more, and xor_pack() looks at
 * its limit only where a new piece begins. */
#define PENC_LONGS ((8 * 8 * TILE + 8 * 8 * TILE / 128 + 16 + 256) / 4)
static ULONG penc_mem[2][PENC_LONGS], ptile_mem[8 * 8 * TILE / 4];
static ULONG pwork_mem[8 * 8 * TILE / 4], pold_mem[8 * 8 * TILE / 4];
/* A full colour tile is three times as big: while one is in use the five
 * buffers move into tc_mem, so a 68000 without a graphics card never pays
 * for them. */
#define TC_BUF (3 * TILE * TILE + 3 * TILE * TILE / 64 + 64)
static UBYTE *tc_mem;
static UBYTE *penc_at[2] = {(UBYTE *)penc_mem[0], (UBYTE *)penc_mem[1]};
static UBYTE *ptile_at = (UBYTE *)ptile_mem, *pwork_at = (UBYTE *)pwork_mem, *pold_at = (UBYTE *)pold_mem;
#define penc(i) penc_at[i]
#define ptile ptile_at
#define pwork pwork_at
#define pold pold_at

static BOOL tc_buffers(BOOL on)
{
    if (on && !tc_mem && (tc_mem = AllocVec(5 * TC_BUF, MEMF_ANY))) {
        penc_at[0] = tc_mem, penc_at[1] = tc_mem + TC_BUF;
        ptile_at = tc_mem + 2 * TC_BUF, pwork_at = tc_mem + 3 * TC_BUF, pold_at = tc_mem + 4 * TC_BUF;
    } else if (!on && tc_mem) {
        FreeVec(tc_mem);
        tc_mem = NULL;
        penc_at[0] = (UBYTE *)penc_mem[0], penc_at[1] = (UBYTE *)penc_mem[1];
        ptile_at = (UBYTE *)ptile_mem, pwork_at = (UBYTE *)pwork_mem, pold_at = (UBYTE *)pold_mem;
    }
    return !on || tc_mem;
}

static void free_planar(void)
{
    FreeVec(pref);
    FreeVec(pcur);
    FreeVec(pvalid);
    FreeVec(porder);
    pref = pcur = pvalid = porder = NULL;
    pw = ph = 0;
    pbm = NULL;
    pcolours = -1;
}

/* A planar screen we can read straight: chipset, 1..8 planes. */
static BOOL planar_ok(struct Screen *scr)
{
    struct BitMap *bm = scr->RastPort.BitMap;
    ULONG depth = bm_depth(bm);

    return !is_rtg(scr) && depth >= 1 && depth <= 8 &&
           (!os39 || (GetBitMapAttr(bm, BMA_FLAGS) & BMF_STANDARD));
}

/* New size, depth or screen: start from scratch, the client gets it all. */
static BOOL fit_planar(struct Screen *scr)
{
    struct BitMap *bm = scr->RastPort.BitMap;
    LONG w = scr->Width, h = scr->Height, depth = bm_depth(bm);

    if (pref && w == pw && h == ph && depth == pdepth && bm == pbm)
        return TRUE;
    free_planar();
    pcols = (w + TILE - 1) / TILE;
    prows = (h + TILE - 1) / TILE;
    pbpr = pcols * (TILE / 8);
    pref = AllocVec(depth * h * pbpr, MEMF_ANY | MEMF_CLEAR);
    pcur = AllocVec(depth * h * pbpr, MEMF_ANY | MEMF_CLEAR);
    pvalid = AllocVec(3 * pcols * prows, MEMF_ANY | MEMF_CLEAR);
    porder = AllocVec(pcols * prows * sizeof(UWORD), MEMF_ANY);
    if (!pref || !pcur || !pvalid || !porder) {
        free_planar();
        return FALSE;
    }
    plo = pvalid + pcols * prows, phi = plo + pcols * prows;
    pw = w, ph = h, pdepth = depth, pbm = bm;
    pplane = h * pbpr;
    return TRUE;
}

/* n longs side by side; -1 if all equal, else n-1 minus the index of the first
 * that differs. cmpm.l and dbne: the tightest compare loop a 68000 knows,
 * 30 cycles a long. dbne counts a word, so n stays below 32768. */
#if defined(__amigaos4__)
static inline LONG cmp_longs(const ULONG *a, const ULONG *b, LONG n)
{
    LONG i;

    for (i = 0; i < n; i++)
        if (a[i] != b[i])
            return n - 1 - i;
    return -1;
}
#elif defined(__VBCC__)
LONG cmp_longs(__reg("a0") const ULONG *a, __reg("a1") const ULONG *b, __reg("d0") LONG n) =
    "\tsubq.w\t#1,d0\n\tcmpm.l\t(a0)+,(a1)+\n\tdbne\td0,*-2\n\text.l\td0";
#else
static inline LONG cmp_longs(const ULONG *a, const ULONG *b, LONG n)
{
    __asm__ volatile("subq.w #1,%0\n1:\tcmpm.l (%1)+,(%2)+\n\tdbne %0,1b\n\text.l %0"
                     : "+d"(n), "+a"(a), "+a"(b) : : "cc", "memory");
    return n;
}
#endif

/* Goes on to the first row with a long that differs: src and old are at its
 * start then, rows counts it and those to come, at is the long. rows 0: none.
 * n longs a row, n > 0; smod and omod from the end of a row to the next. */
struct scan {
    const UBYTE *src, *old;
    LONG rows, at;
};

#if defined(__VBCC__) && !defined(__amigaos4__)
void next_diff(__reg("a2") struct scan *s, __reg("d0") LONG n, __reg("d1") LONG smod, __reg("d2") LONG omod) =
    "\tmovem.l\td2-d6/a2-a3,-(sp)\n"
    "\tmovem.l\t(a2),a0-a1/a3\n"
    "\tmove.l\ta3,d4\n"
    "\tbeq.s\t.nnone\n"
    "\tsubq.w\t#1,d0\n"
    "\tsubq.w\t#1,d4\n"
    ".nrow:\tmove.w\td0,d3\n"
    ".nlong:\tcmpm.l\t(a0)+,(a1)+\n"
    "\tdbne\td3,.nlong\n"
    "\tbne.s\t.nhit\n"
    "\tadda.l\td1,a0\n"
    "\tadda.l\td2,a1\n"
    "\tdbra\td4,.nrow\n"
    "\tclr.l\t8(a2)\n"
    "\tbra.s\t.nnone\n"
    ".nhit:\tmoveq\t#0,d5\n"
    "\tmove.w\td0,d5\n"
    "\tsub.w\td3,d5\n"
    "\tmove.l\td5,12(a2)\n"
    "\taddq.w\t#1,d5\n"
    "\tadd.w\td5,d5\n"
    "\tadd.w\td5,d5\n"
    "\tsuba.l\td5,a0\n"
    "\tsuba.l\td5,a1\n"
    "\tmoveq\t#0,d6\n"
    "\tmove.w\td4,d6\n"
    "\taddq.l\t#1,d6\n"
    "\tmovem.l\ta0-a1,(a2)\n"
    "\tmove.l\td6,8(a2)\n"
    ".nnone:\tmovem.l\t(sp)+,d2-d6/a2-a3";
#else
static void next_diff(struct scan *s, LONG n, LONG smod, LONG omod)
{
    LONG r;

    for (; s->rows > 0; s->rows--, s->src += 4 * n + smod, s->old += 4 * n + omod)
        if ((r = cmp_longs((const ULONG *)s->src, (const ULONG *)s->old, n)) >= 0) {
            s->at = n - 1 - r;
            return;
        }
}
#endif

/* Row y of the tile v points to in pvalid is not what the client has. */
static void row_differs(UBYTE *v, LONG y)
{
    LONG tiles = plo - pvalid;

    if (!(*v & DIFF))
        *v |= DIFF, v[tiles] = v[2 * tiles] = (UBYTE)y;
    else if (y < v[tiles])
        v[tiles] = (UBYTE)y;
    else if (y > v[2 * tiles])
        v[2 * tiles] = (UBYTE)y;
}

/* Marks the tiles of tile row ty, columns tx0..tx1, that moved on from pref.
 * Row by row across the whole width, as the planes lie in memory: one pass
 * over chip RAM, and a quiet screen costs nothing more. Only every step-th row
 * of pixels from first on; 0 and 1 for all. */
static void scan_changes(struct BitMap *bm, LONG ty, LONG tx0, LONG tx1, LONG first, LONG step)
{
    LONG y0 = ty * TILE, th = y0 + TILE < ph ? TILE : ph - y0, p, y, i, n;
    LONG full = tx1 - tx0 + 1, ebw = 0, count = (th - first + step - 1) / step;
    LONG ostep = step * pbpr, sstep = step * bm->BytesPerRow, skip = (y0 + first) * bm->BytesPerRow + tx0 * (TILE / 8);
    const UBYTE *ref = pref + (y0 + first) * pbpr + tx0 * (TILE / 8);
    UBYTE *mark = pvalid + ty * pcols + tx0;
    struct scan s;

    if (tx1 * TILE + TILE > pw) {  /* the last column is narrower: bytes for that one */
        ebw = (pw - tx1 * TILE + 7) >> 3;
        full--;
    }
    n = full * (TILE / 32);
    for (p = 0; p < pdepth && count > 0; p++, ref += pplane) {
        PLANEPTR plane = bm->Planes[p];

        if (plane == NULL || plane == (PLANEPTR)-1) {  /* V39 constant planes */
            UBYTE fill = plane ? 0xFF : 0;
            const UBYTE *old = ref;
            for (y = first; y < th; y += step, old += ostep)
                for (i = 0; i < full * 8 + ebw; i++)
                    if (old[i] != fill)
                        row_differs(mark + (i >> 3), y);
            continue;
        }
        s.src = plane + skip, s.old = ref, s.rows = full > 0 ? count : 0;
        for (;;) {
            LONG at, r;
            next_diff(&s, n, sstep - 4 * n, ostep - 4 * n);
            if (!s.rows)
                break;
            y = first + (count - s.rows) * step;
            for (at = s.at;;) {
                row_differs(mark + (at >> 1), y);
                at = (at | 1) + 1;  /* on to the next tile */
                if (at >= n || (r = cmp_longs((const ULONG *)s.src + at, (const ULONG *)s.old + at, n - at)) < 0)
                    break;
                at = n - 1 - r;
            }
            s.src += sstep, s.old += ostep, s.rows--;
        }
        if (ebw) {
            const UBYTE *src = plane + skip + full * 8, *old = ref + full * 8;
            for (y = first; y < th; y += step, src += sstep, old += ostep)
                for (i = 0; i < ebw; i++)
                    if (src[i] != old[i]) {
                        row_differs(mark + full, y);
                        break;
                    }
        }
    }
}

/* th rows of two longs. The steps count from the second long. */
#if defined(__VBCC__) && !defined(__amigaos4__)
void copy_tile(__reg("a0") const UBYTE *src, __reg("a1") UBYTE *dst, __reg("d0") LONG th, __reg("d1") LONG sstep,
               __reg("a2") LONG dstep) =
    "\tsubq.w\t#1,d0\n\tmove.l\t(a0)+,(a1)+\n\tmove.l\t(a0),(a1)\n\tadda.l\td1,a0\n\tadda.l\ta2,a1\n"
    "\tdbra\td0,*-8";
#else
static void copy_tile(const UBYTE *src, UBYTE *dst, LONG th, LONG sstep, LONG dstep)
{
    for (; th > 0; th--, src += sstep + 4, dst += dstep + 4) {
        ((ULONG *)dst)[0] = ((const ULONG *)src)[0];
        ((ULONG *)dst)[1] = ((const ULONG *)src)[1];
    }
}
#endif

/* Copies th rows of bw bytes, the strides apart. The common case is a full tile:
 * two longs a row, pointers only. Multiplies are a library call on a 68000,
 * so none in here. */
static void copy_rows(UBYTE *dst, LONG dstep, const UBYTE *src, LONG sstep, LONG bw, LONG th)
{
    if (bw == 8) {
        if (th > 0)
            copy_tile(src, dst, th, sstep - 4, dstep - 4);
    } else {
        while (th-- > 0) {
            LONG i;
            for (i = 0; i < bw; i++)
                dst[i] = src[i];
            dst += dstep, src += sstep;
        }
    }
}

/* Rows lo..hi of a tile from the screen into pcur, to be packed after Intuition
 * is let go. The others are there already: pcur is pref where nothing changed. */
static void grab_tile(struct BitMap *bm, LONG tx, LONG ty, LONG lo, LONG hi)
{
    LONG bx = tx * (TILE / 8), y0 = ty * TILE + lo, p, y;
    LONG bw = ((tx * TILE + TILE < pw ? TILE : pw - tx * TILE) + 7) >> 3;
    LONG th = hi - lo + 1;
    UBYTE *dst = pcur + y0 * pbpr + bx;

    for (p = 0; p < pdepth; p++, dst += ph * pbpr) {
        PLANEPTR plane = bm->Planes[p];
        if (plane == NULL || plane == (PLANEPTR)-1) {  /* V39 constant planes */
            UBYTE *d = dst;
            for (y = 0; y < th; y++, d += pbpr)
                memset(d, plane ? 0xFF : 0, bw);
        } else
            copy_rows(dst, pbpr, plane + y0 * bm->BytesPerRow + bx, bm->BytesPerRow, bw, th);
    }
}

/* PackBits: n < 128 then n+1 literals, n > 128 then the next byte 257-n times.
 * The search for a run keeps to a few registers and one load a byte; the
 * bookkeeping only happens at a run: the 68000 has no time for second looks. */
static LONG packbits(const UBYTE *s, LONG len, UBYTE *d)
{
    const UBYTE *end = s + len, *stop = end - 2, *lit = s, *r, *q, *lim;
    UBYTE *start = d, c, n;
    LONG k;

    if (len >= 3) {
        c = *s++;  /* s is one past the byte a run might start at, c */
        for (;;) {
            while (s <= stop) {
                if ((n = *s++) != c) {
                    c = n;
                    continue;
                }
                if (*s == c)  /* three alike */
                    goto run;
                c = *s++;  /* two alike, then another: look on from there */
            }
            break;
run:
            s -= 2;
            while (lit < s) {  /* literals waiting in front of the run */
                k = s - lit > 128 ? 128 : s - lit;
                *d++ = (UBYTE)(k - 1);
                memcpy(d, lit, k);
                d += k, lit += k;
            }
            q = end - s > 16 ? s + 16 : end;
            for (r = s + 3; r < q && *r == c; r++)
                ;
            if (r == q && r < end) {  /* a long run: four bytes a compare once aligned */
                ULONG four = c;
                lim = end - s > 128 ? s + 128 : end;
                for (; r < lim && ((ULONG)r & 3) && *r == c; r++)
                    ;
                four |= four << 8;
                four |= four << 16;
                if (!((ULONG)r & 3))
                    while (lim - r >= 4 && *(const ULONG *)r == four)
                        r += 4;
                for (; r < lim && *r == c; r++)
                    ;
            }
            *d++ = (UBYTE)(257 - (r - s));
            *d++ = c;
            s = lit = r;
            if (s >= stop)
                break;
            c = *s++;
        }
    }
    while (lit < end) {
        k = end - lit > 128 ? 128 : end - lit;
        *d++ = (UBYTE)(k - 1);
        memcpy(d, lit, k);
        d += k, lit += k;
    }
    return d - start;
}

/* No PackBits of n bytes is shorter than this: every code covers 128 bytes at
 * most and takes two at least. A method that cannot beat the best so far is
 * not tried, and the tile comes out the same, only sooner. */
#define PB_MIN(n) ((((n) + 127) >> 7) << 1)

/* A tile's bytes, plane after plane, row after row, bw bytes a row. */
static LONG tile_bytes(const UBYTE *planes, LONG tx, LONG ty, LONG bw, LONG th, UBYTE *dst)
{
    const UBYTE *src = planes + ty * TILE * pbpr + tx * (TILE / 8);
    LONG p, plane = ph * pbpr;

    for (p = 0; p < pdepth; p++, src += plane, dst += bw * th)
        copy_rows(dst, bw, src, pbpr, bw, th);
    return pdepth * bw * th;
}

/* Pointer's neighbourhood first: that is where the eye is. */
static LONG order_tiles(const UBYTE *marks, LONG ncols, UWORD *out,
                        LONG tx0, LONG ty0, LONG tx1, LONG ty1, LONG mx, LONG my)
{
    LONG pass, tx, ty, n = 0, ptx = mx / TILE, pty = my / TILE;

    for (pass = 0; pass < 2; pass++)
        for (ty = ty0; ty <= ty1; ty++)
            for (tx = tx0; tx <= tx1; tx++) {
                BOOL near = tx >= ptx - 1 && tx <= ptx + 1 && ty >= pty - 1 && ty <= pty + 1;
                if (near == (pass == 0) && (marks[ty * ncols + tx] & SEND))
                    out[n++] = ty * ncols + tx;
            }
    return n;
}

/* Each row XORed with the one above: text and window borders turn into zeros,
 * which PackBits eats for breakfast. Rows of rb bytes; longs when they fit. */
static void xor_rows(const UBYTE *src, UBYTE *dst, LONG rb, LONG rows)
{
    const UBYTE *up = src;
    LONG y, i;

    memcpy(dst, src, rb);
    src += rb, dst += rb;
    for (y = 1; y < rows; y++, up += rb, src += rb, dst += rb) {
        if (!(rb & 3)) {
            const ULONG *s = (const ULONG *)src, *u = (const ULONG *)up;
            ULONG *d = (ULONG *)dst;
            for (i = rb >> 2; i > 0; i--)
                *d++ = *s++ ^ *u++;
        } else {
            for (i = 0; i < rb; i++)
                dst[i] = src[i] ^ up[i];
        }
    }
}

static void row_xor(const UBYTE *src, UBYTE *dst, LONG bw, LONG th)
{
    LONG p;

    for (p = 0; p < pdepth; p++, src += bw * th, dst += bw * th)
        xor_rows(src, dst, bw, th);
}

/* The old picture, dy rows further down, where this tile sits: what a scrolled
 * window was before. Rows off the screen count as zeros. */
static void shifted_bytes(LONG ttx, LONG tty, LONG bw, LONG th, LONG dy, UBYTE *dst)
{
    LONG p, y;

    for (p = 0; p < pdepth; p++)
        for (y = 0; y < th; y++, dst += bw) {
            LONG sy = tty * TILE + y + dy;
            if (sy < 0 || sy >= ph)
                memset(dst, 0, bw);
            else
                memcpy(dst, pref + (p * ph + sy) * pbpr + ttx * (TILE / 8), bw);
        }
}

/* Did the client have every tile the shifted rows come from, before this frame? */
static BOOL shift_ok(LONG ttx, LONG tty, LONG th, LONG dy)
{
    LONG top = tty * TILE + dy, bottom = top + th - 1, r;

    if (top < 0) top = 0;
    if (bottom >= ph) bottom = ph - 1;
    for (r = top / TILE; r <= bottom / TILE && top <= bottom; r++)
        if (!(pvalid[r * pcols + ttx] & 1))
            return FALSE;
    return TRUE;
}

/* Scrolling, the bread and butter of a Shell: a changed row of plane 0 from one
 * of the first tiles the client has, looked up in the old picture of the same
 * column, up to SHIFT_MAX rows either way, nearest first. A match counts once
 * the next rows agree as well; one lonely row is a coincidence, not a scroll. */
#define SHIFT_MAX 256
#define SHIFT_ROWS 8

static BOOL rows_match(const UBYTE *cur, LONG cy, LONG ttx, LONG bw, LONG s, LONG rows)
{
    const UBYTE *old = pref + ttx * (TILE / 8);
    LONG k;

    for (k = 0; k < rows; k++, cur += pbpr)
        if (cy + k + s < 0 || cy + k + s >= ph || memcmp(cur, old + (cy + k + s) * pbpr, bw))
            return FALSE;
    return TRUE;
}

/* Where the row with this long at word offset at turns up in the old picture's
 * column, nearest first; 0 for nowhere. One long a row: the rest is only looked
 * at where that one fits. */
static LONG find_row(const UBYTE *cur, LONG y, LONG ttx, LONG bw, LONG at)
{
    const UBYTE *old = pref + ttx * (TILE / 8) + at + y * pbpr, *up = old, *down = old;
    ULONG key = *(const ULONG *)(cur + at);
    LONG s, above = y, below = ph - 1 - y;

    for (s = 1; s <= SHIFT_MAX && (above > 0 || below > 0); s++) {
        down += pbpr, up -= pbpr;
        if (below-- > 0 && *(const ULONG *)down == key && rows_match(cur, y, ttx, bw, s, SHIFT_ROWS))
            return s;
        if (above-- > 0 && *(const ULONG *)up == key && rows_match(cur, y, ttx, bw, -s, SHIFT_ROWS))
            return -s;
    }
    return 0;
}

static LONG find_dy(LONG n)
{
    LONG i, r, s, tries = 0;

    if (n < 3)  /* a letter, a clock: nothing scrolls in so few tiles */
        return 0;
    for (i = 0; i < n && tries < 3; i++) {
        LONG t = ((UWORD *)porder)[i], ttx = t % pcols, tty = t / pcols;
        LONG py = tty * TILE, th = py + TILE < ph ? TILE : ph - py;
        const UBYTE *cur = pcur + py * pbpr + ttx * (TILE / 8);
        const UBYTE *old = pref + py * pbpr + ttx * (TILE / 8);

        if (!(pvalid[t] & 1) || ttx * TILE + TILE > pw)
            continue;
        cur += plo[t] * pbpr, old += plo[t] * pbpr;
        for (r = plo[t]; r + SHIFT_ROWS <= th; r++, cur += pbpr, old += pbpr) {
            const ULONG *c = (const ULONG *)cur, *o = (const ULONG *)old;
            LONG at = c[0] && c[0] != o[0] ? 0 : c[1] && c[1] != o[1] ? 4 : -1;

            if (at < 0 || c[at >> 2] == 0xFFFFFFFFUL)
                continue;  /* empty, full or unchanged rows tell nothing */
            tries++;
            if ((s = find_row(cur, py + r, ttx, TILE / 8, at)))
                return s;
            break;  /* this tile didn't scroll, try the next */
        }
    }
    return 0;
}

static BOOL frame_chunky(BOOL force, LONG x, LONG y, LONG w, LONG h);

/* FRAME arg 8 or 16: tiles may come deflated as well (method bit 32), when that
 * is shorter. Level 1 or 2, as the client asked for this frame. */
static LONG frame_level;
/* Both bits, from protocol 8: the line is fast. Then a tile gets one quick way to
 * pack and no search for the smallest, which took most of a frame's time. */
static BOOL frame_light;
static struct zpack *frame_z;
static struct zpack *z_new(LONG level, LONG osize);
static void z_free(struct zpack *z);
static LONG z_pack(struct zpack *z, const UBYTE *data, LONG n);
static UBYTE *zpack_out(struct zpack *z);
static LONG zpack_level(struct zpack *z);

static UBYTE *pack_tile(UBYTE *data, LONG *len, LONG *method)
{
    LONG n;

    if (!frame_level || *len < 64)
        return data;
    if (frame_z && zpack_level(frame_z) != frame_level) {
        z_free(frame_z);
        frame_z = NULL;
    }
    if (!frame_z && !(frame_z = z_new(frame_level, 3 * TILE * TILE + 3 * TILE * TILE / 8 + 256)))
        return data;
    n = z_pack(frame_z, data, *len);
    if (n + 8 >= *len)
        return data;
    *len = n;
    *method |= 32;
    return zpack_out(frame_z);
}

/* The inner loop of xor_pack(): rows of two longs, cur against other, both step
 * bytes further after each. Equal longs count as zeros, the rest goes out as
 * literals; keep: into other as well. p holds what carries over to the next call;
 * p->d is NULL once it ran over p->end. */
struct packer {
    UBYTE *d, *head;  /* where the next byte goes; the count of the literals being written, or NULL */
    LONG zeros;       /* bytes of zeros not written yet */
    UBYTE *end;
};

#if defined(__VBCC__) && !defined(__amigaos4__)
/* An equal row takes 86 cycles, the compiler's loop took 370. */
void pack_rows(__reg("a0") const UBYTE *cur, __reg("a1") UBYTE *other, __reg("a2") struct packer *p,
               __reg("d0") LONG rows, __reg("d1") LONG step, __reg("d2") LONG keep) =
    "\tmovem.l\td2-d4/d7/a2-a3/a6,-(sp)\n"
    "\tmove.l\ta2,a6\n"
    "\tmove.l\td2,d7\n"
    "\tmove.l\td1,d3\n"
    "\tmove.l\td0,d4\n"
    "\tsubq.w\t#1,d4\n"
    "\tmovem.l\t(a6),d0/a3\n"
    "\tmove.l\td0,a2\n"
    "\tmove.l\t8(a6),d2\n"
    ".prow:\tcmpm.l\t(a0)+,(a1)+\n"
    "\tbne.s\t.pone\n"
    "\tcmpm.l\t(a0)+,(a1)+\n"
    "\tbne.s\t.ptwo\n"
    "\taddq.w\t#8,d2\n"
    ".pnext:\tadda.l\td3,a0\n"
    "\tadda.l\td3,a1\n"
    "\tdbra\td4,.prow\n"
    "\tmovem.l\ta2-a3,(a6)\n"
    "\tmove.l\td2,8(a6)\n"
    "\tbra\t.pend\n"
    ".pone:\tbsr.s\t.pput\n"
    "\tcmpm.l\t(a0)+,(a1)+\n"
    "\tbne.s\t.pboth\n"
    "\taddq.w\t#4,d2\n"
    "\tbra.s\t.pnext\n"
    ".ptwo:\taddq.w\t#4,d2\n"
    ".pboth:\tbsr.s\t.pput\n"
    "\tbra.s\t.pnext\n"
    ".pput:\tmove.l\t-4(a0),d0\n"  /* one long that differs */
    "\tmove.l\t-4(a1),d1\n"
    "\teor.l\td0,d1\n"
    "\ttst.w\td7\n"
    "\tbeq.s\t.pkept\n"
    "\tmove.l\td0,-4(a1)\n"
    ".pkept:\ttst.w\td2\n"
    "\tbeq.s\t.pmore\n"
    "\tmove.l\ta3,d0\n"  /* zeros first: ends the literals before them */
    "\tbeq.s\t.pzero\n"
    "\tmove.w\ta2,d0\n"
    "\tsub.w\ta3,d0\n"
    "\tsubq.w\t#2,d0\n"
    "\tmove.b\td0,(a3)\n"
    ".pzero:\tcmp.w\t#128,d2\n"
    "\tbls.s\t.plast\n"
    "\tmove.b\t#129,(a2)+\n"
    "\tclr.b\t(a2)+\n"
    "\tsub.w\t#128,d2\n"
    "\tbra.s\t.pzero\n"
    ".plast:\tneg.b\td2\n"  /* 257 - zeros, as a byte */
    "\taddq.b\t#1,d2\n"
    "\tmove.b\td2,(a2)+\n"
    "\tclr.b\t(a2)+\n"
    "\tmoveq\t#0,d2\n"
    ".phead:\tcmpa.l\t12(a6),a2\n"
    "\tbcc.s\t.pover\n"
    "\tmove.l\ta2,a3\n"
    "\taddq.l\t#1,a2\n"
    ".plong:\tmove.w\ta2,d0\n"
    "\tlsr.w\t#1,d0\n"
    "\tbcs.s\t.podd\n"
    "\tmove.l\td1,(a2)+\n"
    "\trts\n"
    ".podd:\trol.l\t#8,d1\n"
    "\tmove.b\td1,(a2)+\n"
    "\tswap\td1\n"
    "\tmove.w\td1,(a2)+\n"
    "\tswap\td1\n"
    "\tmove.w\td1,-(sp)\n"
    "\tmove.b\t(sp)+,(a2)+\n"
    "\trts\n"
    ".pmore:\tmove.l\ta3,d0\n"
    "\tbeq.s\t.phead\n"
    "\tmove.w\ta2,d0\n"
    "\tsub.w\ta3,d0\n"
    "\tcmp.w\t#124,d0\n"
    "\tbls.s\t.plong\n"
    "\tsubq.w\t#2,d0\n"  /* 128 literals at most in one go */
    "\tmove.b\td0,(a3)\n"
    "\tbra.s\t.phead\n"
    ".pover:\taddq.l\t#4,sp\n"
    "\tclr.l\t(a6)\n"
    ".pend:\tmovem.l\t(sp)+,d2-d4/d7/a2-a3/a6";
#else
static void pack_zeros(struct packer *p)
{
    if (p->head)
        *p->head = (UBYTE)(p->d - p->head - 2);
    p->head = NULL;
    for (; p->zeros > 128; p->zeros -= 128)
        *p->d++ = 129, *p->d++ = 0;
    *p->d++ = (UBYTE)(257 - p->zeros), *p->d++ = 0;
    p->zeros = 0;
}

static void pack_rows(const UBYTE *cur, UBYTE *other, struct packer *p, LONG rows, LONG step, LONG keep)
{
    LONG i;

    for (; rows > 0; rows--, cur += step, other += step)
        for (i = 0; i < 2; i++, cur += 4, other += 4) {
            ULONG x = *(const ULONG *)cur ^ *(const ULONG *)other;

            if (!x) {
                p->zeros += 4;
                continue;
            }
            if (keep)
                *(ULONG *)other = *(const ULONG *)cur;
            if (p->zeros)
                pack_zeros(p);
            if (!p->head || p->d - p->head > 124) {  /* 128 literals at most in one go */
                if (p->d >= p->end) {
                    p->d = NULL;
                    return;
                }
                if (p->head)
                    *p->head = (UBYTE)(p->d - p->head - 2);
                p->head = p->d++;
            }
            memcpy(p->d, &x, 4);
            p->d += 4;
        }
}
#endif

/* PackBits of a full tile XORed with something, straight from the planes and a
 * long at a time: zeros become runs, every other long goes as it is. Not the
 * smallest a tile can get, but a 68000 is through with it many times sooner.
 * other: the picture to compare with, a plane's size apart like cur, or NULL for
 * each row against the one above. Only rows lo..hi are looked at, the others are
 * known to be equal. keep: other becomes cur on the way. Returns the size, or limit when it would not be below that (then keep has done only a part). */
static LONG xor_pack(const UBYTE *cur, UBYTE *other, LONG th, LONG lo, LONG hi, BOOL keep, UBYTE *out, LONG limit)
{
    static ULONG nothing[TILE / 32];
    LONG i, n, step = pbpr - TILE / 8, plane = pplane;
    LONG top = (WORD)lo * (WORD)pbpr;
    struct packer p;
    UBYTE *d;

    p.d = out, p.head = NULL, p.zeros = 0, p.end = out + limit;
    /* A plane in one go, or its first row and then the others. One call only:
     * the assembler version goes in where it is called, labels and all. */
    for (n = other ? pdepth : 2 * pdepth, i = 0; i < n && p.d; i++) {
        const UBYTE *with = other;
        LONG from = top, rows = hi - lo + 1;

        if (!other) {
            from = i & 1 ? pbpr : 0, rows = i & 1 ? th - 1 : 1;
            with = i & 1 ? cur : (const UBYTE *)nothing;
        }
        if (other)
            with += from, p.zeros += lo * (TILE / 8);
        if (rows > 0)
            pack_rows(cur + from, (UBYTE *)with, &p, rows, step, keep);
        if (other)
            cur += plane, other += plane, p.zeros += (th - 1 - hi) * (TILE / 8);
        else if (i & 1)
            cur += plane;
    }
    if (!(d = p.d))
        return limit;
    if (p.head)
        *p.head = (UBYTE)(d - p.head - 2);
    for (; p.zeros > 128; p.zeros -= 128)
        *d++ = 129, *d++ = 0;
    if (p.zeros)
        *d++ = (UBYTE)(257 - p.zeros), *d++ = 0;
    return d - out < limit ? d - out : limit;
}

/* A full tile the quick way: the difference to what the client has, or to that
 * moved by dy rows; rows against rows when there is nothing to compare with or
 * too much changed. keep: no other tile of this frame needs the old picture.
 * *done: pref has the new tile already. */
#define TIGHT 8  /* a tile at an eighth of its size is small enough to stop looking */

static LONG quick_tile(LONG ttx, LONG tty, LONG th, LONG lo, LONG hi, BOOL had, BOOL keep, LONG dy, LONG *pmethod, LONG *pb,
                       BOOL *done)
{
    LONG raw = (WORD)pdepth * (WORD)th * (TILE / 8), best = raw, size, b = 0;
    LONG at = (WORD)(tty * TILE) * (WORD)pbpr + ttx * (TILE / 8);
    LONG top = tty * TILE + dy;
    const UBYTE *cur = pcur + at;

    *pmethod = 0;
    *done = FALSE;
    if (dy && hi - lo >= SHIFT_ROWS && top >= 0 && top + th <= ph) {
        be16(penc(0), (UWORD)dy);
        if ((size = xor_pack(cur, pref + at + dy * pbpr, th, 0, th - 1, FALSE, penc(0) + 2, best - 2) + 2) < best)
            best = size, *pmethod = 2 | 8, b = 1;
    }
    if (had && best > raw / TIGHT) {
        if ((size = xor_pack(cur, pref + at, th, lo, hi, keep, penc(b), best)) < best)
            best = size, *pmethod = 2, b = 1 - b, *done = keep;
    }
    if (best > raw / TIGHT && (size = xor_pack(cur, NULL, th, 0, th - 1, FALSE, penc(b), best)) < best)
        best = size, *pmethod = 1 | 4, b = 1 - b;
    b = 1 - b;  /* the one that holds the best */
    if (!*pmethod)
        tile_bytes(pcur, ttx, tty, TILE / 8, th, penc(b = 0));
    *pb = b;
    return best;
}

/* Every way we know for planar tile ttx, tty, the shortest wins, as
 * chunky_tile() does it. ext: row XOR too. */
static LONG planar_tile(LONG ttx, LONG tty, LONG bw, LONG th, BOOL ext, BOOL had, LONG dy,
                        LONG *pmethod, LONG *pb)
{
    LONG size, raw, best, method, k, b = 0;

    raw = tile_bytes(pcur, ttx, tty, bw, th, ptile);
    best = packbits(ptile, raw, penc(0));
    method = 1;
    if (ext && best > raw / 4) {  /* rows against rows: text, borders, patterns.
         * Not for tiles PackBits already squeezed: a 68000 pays a second
         * pass for a percent or two. */
        row_xor(ptile, pwork, bw, th);
        if ((size = packbits(pwork, raw, penc(1 - b))) < best)
            best = size, method = 1 | 4, b = 1 - b;
    }
    if (had && PB_MIN(raw) < best) {  /* the client has the old tile: send the difference */
        ULONG *a = (ULONG *)pwork, *c = (ULONG *)ptile, *o = (ULONG *)pold;
        tile_bytes(pref, ttx, tty, bw, th, pold);
        for (k = (raw + 3) >> 2; k > 0; k--)
            *a++ = *c++ ^ *o++;
        if ((size = packbits(pwork, raw, penc(1 - b))) < best)
            best = size, method = 2, b = 1 - b;
    }
    if (dy && PB_MIN(raw) + 2 < best) {  /* scrolled: the old rows, moved */
        ULONG *a = (ULONG *)pwork, *c = (ULONG *)ptile, *o = (ULONG *)pold;
        shifted_bytes(ttx, tty, bw, th, dy, pold);
        for (k = (raw + 3) >> 2; k > 0; k--)
            *a++ = *c++ ^ *o++;
        if ((size = packbits(pwork, raw, penc(1 - b) + 2) + 2) < best) {
            be16(penc(1 - b), (UWORD)dy);
            best = size, method = 2 | 8, b = 1 - b;
        }
    }
    if (best >= raw) {  /* noise beats every trick: raw then */
        memcpy(penc(b), ptile, raw);
        best = raw, method = 0;
    }
    *pmethod = method;
    *pb = b;
    return best;
}

/* Fills prgb with the screen's palette; TRUE when it is not the client's (ppal). */
static BOOL planar_palette(struct Screen *scr, LONG *count)
{
    ULONG mode = GetVPModeID(&scr->ViewPort);
    LONG colours = (mode & EXTRAHALFBRITE_KEY) && pdepth == 6 ? 32 : 1L << pdepth, i;

    if (colours > scr->ViewPort.ColorMap->Count)
        colours = scr->ViewPort.ColorMap->Count;
    *count = colours;
    get_rgb32(scr->ViewPort.ColorMap, 0, colours, prgb);
    if (colours != pcolours)
        return TRUE;
    for (i = 0; i < 3 * colours; i++)
        if ((UBYTE)(prgb[i] >> 24) != ppal[i])
            return TRUE;
    return FALSE;
}

static BOOL planar_poor;  /* no memory for the planes: the chunky way then */
static UBYTE shown_as;    /* the last frame's kind, 1 planar, 2 chunky or classic */

/* FRAME with arg 2: planar tiles for chipset screens, else the classic ones.
 * See "planar" in docs/PROTOCOL.md. */
static BOOL frame_planar(BOOL force, BOOL ext, LONG x, LONG y, LONG w, LONG h)
{
    struct Screen *scr;
    ULONG lock, mode;
    LONG x1, y1, tx, ty, tx1, ty1, n, i, count = 0, colours, mx, my, dy;
    UBYTE head[8], flags = 0, *v;
    BOOL ok, known;

    lock = LockIBase(0);
    scr = pictured();
    ok = planar_ok(scr);
    planar_poor = ok && !fit_planar(scr);
    if (!ok || planar_poor) {
        UnlockIBase(lock);
        shown_as = 2;
        ObtainSemaphore(&picture);
        if (ext) {  /* format 2: chunky with all the tricks */
            ok = frame_chunky(force, x, y, w, h);
        } else {
            head[0] = 0;  /* classic tiles follow */
            ok = put(head, 1) && frame_locked(force, x, y, w, h);
        }
        ReleaseSemaphore(&picture);
        if (wanted)
            Signal(reader, SIGBREAKF_CTRL_F);
        return ok;
    }
    shown_as = 1;
    zz.shown = FALSE;  /* a chipset screen, not through the card: the next look */
    zz.scr = NULL;     /* through it takes a new pass */
    /* Skipping and XOR need the client to hold pref: same connection, or the
     * CLIENT id it was made for. Anyone else gets everything. */
    known = pconn == conn_serial || (client_id && powner == client_id);
    if (!known)
        force = TRUE;
    mode = GetVPModeID(&scr->ViewPort);
    if ((mode & HAM_KEY) && (pdepth == 6 || pdepth == 8))
        flags |= 1;
    if ((mode & EXTRAHALFBRITE_KEY) && pdepth == 6)
        flags |= 4;
    pflags = flags;
    if (planar_palette(scr, &colours) || force) {
        flags |= 2;
        for (i = 0; i < 3 * colours; i++)
            ppal[i] = prgb[i] >> 24;
        pcolours = colours;
    }
    x1 = w ? x + w : 0x7FFF;
    y1 = h ? y + h : 0x7FFF;
    if (x1 > pw) x1 = pw;
    if (y1 > ph) y1 = ph;
    tx1 = (x1 - 1) / TILE, ty1 = (y1 - 1) / TILE;
    for (ty = y / TILE; ty <= ty1 && x < x1 && y < y1; ty++) {
        LONG th = ty * TILE + TILE < ph ? TILE : ph - ty * TILE;

        if (!force && !waited)  /* wait_change() has marked them */
            scan_changes(scr->RastPort.BitMap, ty, x / TILE, tx1, 0, 1);
        for (tx = x / TILE; tx <= tx1; tx++) {
            v = pvalid + ty * pcols + tx;
            if (force || !(*v & 1) || (*v & DIFF)) {
                i = ty * pcols + tx;
                if (force || !(*v & 1))
                    plo[i] = 0, phi[i] = (UBYTE)(th - 1);
                else if (waited) {  /* seen in every LOOK_ROWSth row only: the ones next to it as well */
                    plo[i] = plo[i] < LOOK_ROWS ? 0 : plo[i] - (LOOK_ROWS - 1);
                    phi[i] = phi[i] + LOOK_ROWS > th ? (UBYTE)(th - 1) : phi[i] + LOOK_ROWS - 1;
                }
                grab_tile(scr->RastPort.BitMap, tx, ty, plo[i], phi[i]);
                *v = (*v & ~(DIFF | KEPT)) | SEND;
                count++;
            }
        }
    }
    mx = scr->MouseX, my = scr->MouseY;
    UnlockIBase(lock);  /* the rest is pcur and the wire, Intuition may go on */

    head[0] = 1;
    head[1] = pdepth;
    head[2] = flags;
    head[3] = 0;
    be16(head + 4, pw);
    be16(head + 6, ph);
    if (!put(head, 8))
        goto fail;
    if (flags & 2) {
        be16(head, pcolours);
        if (!put(head, 2) || !put(ppal, 3 * pcolours))
            goto fail;
    }
    n = count ? order_tiles(pvalid, pcols, (UWORD *)porder, x / TILE, y / TILE, tx1, ty1, mx, my) : 0;
    frame_tiles = n;
    be32(head, n);
    if (!put(head, 4))
        goto fail;
    dy = ext && !force ? find_dy(n) : 0;
    for (i = 0; i < n; i++) {
        LONG t = ((UWORD *)porder)[i], best, method, b;
        LONG ttx = t % pcols, tty = t / pcols, px = ttx * TILE, py = tty * TILE;
        LONG tw = px + TILE < pw ? TILE : pw - px, th = py + TILE < ph ? TILE : ph - py;
        LONG bw = (tw + 7) >> 3;
        BOOL had = !force && (pvalid[t] & 1), done = FALSE;
        UBYTE *data;

        /* Deflate is asked for where the CPU is fast and the line is slow: only
         * there the search for the smallest pays. */
        if (ext && !frame_level && tw == TILE)
            best = quick_tile(ttx, tty, th, plo[t], phi[t], had, !dy, had && dy && shift_ok(ttx, tty, th, dy) ? dy : 0,
                              &method, &b, &done);
        else
            best = planar_tile(ttx, tty, bw, th, ext, had, had && dy && shift_ok(ttx, tty, th, dy) ? dy : 0,
                               &method, &b);
        if (done)
            pvalid[t] |= KEPT;
        data = ext ? pack_tile(penc(b), &best, &method) : penc(b);
        be16(tile_buf, px);
        be16(tile_buf + 2, py);
        be16(tile_buf + 4, tw);
        be16(tile_buf + 6, th);
        tile_buf[8] = method;
        be32(tile_buf + 9, best);
        /* Out the door as soon as there is a packet's worth, and a look for
         * input between tiles: the pointer must not wait for the picture. */
        if (!put(tile_buf, 13) || !put(data, best) ||
            (out_len >= SEND_EARLY && !flush()) ||
            !sneak_input())
            goto fail;
    }
    /* All out: pref becomes the client's picture. Only now, so the shifted rows
     * above came from the old picture, as the client has it. */
    for (i = 0; i < n; i++) {
        LONG t = ((UWORD *)porder)[i], ttx = t % pcols, tty = t / pcols, p, at;
        LONG bw = ((ttx * TILE + TILE < pw ? TILE : pw - ttx * TILE) + 7) >> 3;

        at = (tty * TILE + plo[t]) * pbpr + ttx * (TILE / 8);
        for (p = 0; p < pdepth && !(pvalid[t] & KEPT); p++, at += pplane)
            copy_rows(pref + at, pbpr, pcur + at, pbpr, bw, phi[t] - plo[t] + 1);
        pvalid[t] = 1;
    }
    pconn = conn_serial;
    powner = client_id;
    return flush();

fail:
    /* Half a frame out: no telling what the client holds, and pcur is no longer
     * pref where nothing changed. Start over. */
    for (i = 0; i < pcols * prows; i++)
        pvalid[i] &= ~(SEND | KEPT);
    pconn = powner = 0;
    return FALSE;
}

/* ---- chunky frames ---------------------------------------------------- */

/* Format 2, for graphics cards and everything else that isn't planar: the
 * RGB332 picture the classic frame keeps (cur, ref), with the tricks of the
 * planar tiles, plus a palette per tile. Most of a desktop is a handful of
 * colours a tile; 1, 2 or 4 bits a pixel say that in a quarter of the bytes. */
static ULONG cconn;  /* connection whose picture ref is, as pconn for planar */

/* The tile's bytes from pic (cur or ref), rows of tw; in full colour plane
 * after plane, red, green, blue. */
static LONG chunky_bytes(const UBYTE *pic, LONG px, LONG py, LONG tw, LONG th, UBYTE *dst)
{
    LONG plane = ref_w * ref_h, p, y;

    for (p = 0; p < pix; p++) {
        const UBYTE *src = pic + p * plane + py * ref_w + px;
        for (y = 0; y < th; y++, src += ref_w, dst += tw)
            memcpy(dst, src, tw);
    }
    return tw * th * pix;
}

/* n pixels of a row as 1 bit indices through slot, top bits first. */
static UBYTE *idx_row1(const UBYTE *p, LONG n, UBYTE *o, const UBYTE *slot)
{
    UBYTE a;

    for (; n >= 8; n -= 8) {
        a = slot[*p++];
        a = (a + a) | slot[*p++];
        a = (a + a) | slot[*p++];
        a = (a + a) | slot[*p++];
        a = (a + a) | slot[*p++];
        a = (a + a) | slot[*p++];
        a = (a + a) | slot[*p++];
        *o++ = (a + a) | slot[*p++];
    }
    if (n > 0) {
        LONG i;
        for (a = 0, i = 0; i < 8; i++)
            a = (a + a) | (i < n ? slot[p[i]] : 0);
        *o++ = a;
    }
    return o;
}

static UBYTE *idx_row2(const UBYTE *p, LONG n, UBYTE *o, const UBYTE *slot)
{
    UBYTE a;

    for (; n >= 4; n -= 4) {
        a = slot[*p++] << 2;
        a = (a | slot[*p++]) << 2;
        a = (a | slot[*p++]) << 2;
        *o++ = a | slot[*p++];
    }
    if (n > 0) {
        LONG i;
        for (a = 0, i = 0; i < 4; i++)
            a = a << 2 | (i < n ? slot[p[i]] : 0);
        *o++ = a;
    }
    return o;
}

static UBYTE *idx_row4(const UBYTE *p, LONG n, UBYTE *o, const UBYTE *slot)
{
    for (; n >= 2; n -= 2, p += 2)
        *o++ = slot[p[0]] << 4 | slot[p[1]];
    if (n > 0)
        *o++ = slot[p[0]] << 4;
    return o;
}

/* The colours of n pixels into col, in the order they come, k known so far,
 * through slot; the new k, or 17 at the 17th. px is long aligned: four pixels
 * like the last one cost one compare. */
#define IDX_PIXEL(v)                            \
    if ((c = (v)) != last && slot[last = c] == 0xFF) { \
        if (k == 16)                            \
            return 17;                          \
        slot[c] = (UBYTE)k;                     \
        col[k++] = c;                           \
    }

static LONG idx_colours(const UBYTE *px, LONG n, UBYTE *col, LONG k, UBYTE *slot)
{
    const ULONG *q = (const ULONG *)px, *qend = q + (n >> 2);
    const UBYTE *p, *end;
    UBYTE last = col[k - 1], c;
    ULONG four = last;

    four |= four << 8;
    four |= four << 16;
    for (;;) {
        while (q < qend && *q == four)
            q++;
        if (q == qend)
            break;
        p = (const UBYTE *)q++;
        IDX_PIXEL(p[0])
        IDX_PIXEL(p[1])
        IDX_PIXEL(p[2])
        IDX_PIXEL(p[3])
        four = last;
        four |= four << 8;
        four |= four << 16;
    }
    for (p = (const UBYTE *)q, end = px + n; p < end; p++)  /* the odd few at the end */
        IDX_PIXEL(*p)
    return k;
}

/* The index rows of a tile whose th rows of tw pixels go through slot to
 * k colours; their size. */
static LONG idx_rows(const UBYTE *px, LONG tw, LONG th, LONG k, UBYTE *rows, const UBYTE *slot)
{
    LONG y, rb;

    if (k == 1) {  /* one colour: nothing but zeros */
        rb = (tw + 7) >> 3;
        memset(rows, 0, rb * th);
    } else if (k == 2) {
        rb = (tw + 7) >> 3;
        for (y = 0; y < th; y++, px += tw)
            rows = idx_row1(px, tw, rows, slot);
    } else if (k <= 4) {
        rb = (tw + 3) >> 2;
        for (y = 0; y < th; y++, px += tw)
            rows = idx_row2(px, tw, rows, slot);
    } else {
        rb = (tw + 1) >> 1;
        for (y = 0; y < th; y++, px += tw)
            rows = idx_row4(px, tw, rows, slot);
    }
    return rb * th;
}

/* Up to 16 colours: u8 k, k colours, then rows of indices, 1/2/4 bits, top
 * bits first, each row on a byte. Returns the index rows' size, 0 if the tile
 * has too many colours; *head gets 1 + k. A pixel like the one before costs a
 * compare; the rows go through idx_row1/2/4(), with the shifts fixed and the
 * lookup table in a register. */
static LONG index_tile(const UBYTE *px, LONG tw, LONG th, UBYTE *dst, LONG *head)
{
    UBYTE *col = dst + 1;
    LONG k, i, n;

    col[0] = *px;
    islot[*px] = 0;
    if ((k = idx_colours(px, tw * th, col, 1, islot)) > 16) {
        for (i = 0; i < 16; i++)
            islot[col[i]] = 0xFF;
        return 0;
    }
    dst[0] = (UBYTE)k;
    *head = 1 + k;
    n = idx_rows(px, tw, th, k, dst + *head, islot);
    for (i = 0; i < k; i++)
        islot[col[i]] = 0xFF;
    return n;
}

/* index_tile() for a full colour tile, plane after plane: u8 k, k times red,
 * green, blue, then the same index rows. idx gets a pixel's index on the
 * way, tw * th bytes. Four pixels like the one before cost three compares;
 * the 17th colour ends it, so a photo gives up within a row or two. */
static const UBYTE ident16[16] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15};

static LONG index_tile3(const UBYTE *t, LONG tw, LONG th, UBYTE *dst, LONG *head, UBYTE *idx)
{
    LONG n = tw * th, i, j, k = 1;
    const UBYTE *r = t, *g = t + n, *b = g + n;
    UBYTE *col = dst + 1, lr = r[0], lg = g[0], lb = b[0], at = 0;
    BOOL longs = !(n & 3);  /* then all three planes are long aligned, as t and idx are */

    col[0] = lr, col[1] = lg, col[2] = lb;
    for (i = 0; i < n; i++) {
        if (longs && !(i & 3)) {
            const ULONG *qr = (const ULONG *)(r + i), *qg = (const ULONG *)(g + i), *qb = (const ULONG *)(b + i);
            ULONG *o = (ULONG *)(idx + i), fr = lr * 0x01010101UL, fg = lg * 0x01010101UL;
            ULONG fb = lb * 0x01010101UL, fi = at * 0x01010101UL;

            for (; i < n && *qr == fr && *qg == fg && *qb == fb; i += 4)
                qr++, qg++, qb++, *o++ = fi;
            if (i == n)
                break;
        }
        if (r[i] != lr || g[i] != lg || b[i] != lb) {
            lr = r[i], lg = g[i], lb = b[i];
            for (j = 0; j < k && (col[3 * j] != lr || col[3 * j + 1] != lg || col[3 * j + 2] != lb); j++)
                ;
            if (j == k) {
                if (k == 16)
                    return 0;
                col[3 * k] = lr, col[3 * k + 1] = lg, col[3 * k + 2] = lb;
                k++;
            }
            at = (UBYTE)j;
        }
        idx[i] = at;
    }
    dst[0] = (UBYTE)k;
    *head = 1 + 3 * k;
    return idx_rows(idx, tw, th, k, dst + *head, ident16);
}

/* n pixels of a full colour tile (three planes of n bytes) as RGB332. */
static void planes_to_332(const UBYTE *t, LONG n, UBYTE *q)
{
    const UBYTE *r = t, *g = t + n, *b = g + n, *lr = to332_at, *lg = lr + 256, *lb = lr + 512;
    UBYTE *end = q + n;

    while (q < end)
        *q++ = lr[*r++] | lg[*g++] | lb[*b++];
}

/* Did the client have every tile the shifted rows come from? */
static BOOL chunky_shift_ok(LONG tx, LONG py, LONG th, LONG dy)
{
    LONG top = py + dy, bottom = top + th - 1, r;

    if (top < 0) top = 0;
    if (bottom >= ref_h) bottom = ref_h - 1;
    for (r = top / TILE; r <= bottom / TILE && top <= bottom; r++)
        if (!(valid[r * cols + tx] & 1))
            return FALSE;
    return TRUE;
}

/* The scroll, as find_dy, on RGB332 rows, in full colour on the green plane;
 * a row of one colour tells nothing. */
static LONG chunky_find_dy(const UWORD *order, LONG n)
{
    LONG i, r, s, k, tries = 0, green = pix == 3 ? ref_w * ref_h : 0;

    for (i = 0; i < n && tries < 4; i++) {
        LONG t = order[i], tx = t % cols, py = (t / cols) * TILE;
        LONG tw = tx * TILE + TILE < ref_w ? TILE : ref_w - tx * TILE;
        LONG th = py + TILE < ref_h ? TILE : ref_h - py;

        if ((valid[t] & (1 | LOSSY)) != 1)  /* a tile the client has as RGB332 matches no row */
            continue;
        tries++;
        for (r = 0; r + SHIFT_ROWS <= th; r++) {
            const UBYTE *row = cur + green + (py + r) * ref_w + tx * TILE;
            for (k = 1; k < tw && row[k] == row[0]; k++)
                ;
            if (k == tw || !memcmp(row, ref + green + (py + r) * ref_w + tx * TILE, tw))
                continue;
            for (s = 1; s <= SHIFT_MAX; s++) {
                LONG d, q;
                for (d = s; d >= -s; d -= 2 * s) {
                    for (q = 0; q < SHIFT_ROWS; q++) {
                        LONG sy = py + r + q + d;
                        if (sy < 0 || sy >= ref_h ||
                            memcmp(row + q * ref_w, ref + green + sy * ref_w + tx * TILE, tw))
                            break;
                    }
                    if (q == SHIFT_ROWS)
                        return d;
                }
            }
            break;
        }
    }
    return 0;
}

/* A full colour tile as RGB332, for a frame that allows it (FRAME arg 64):
 * the shortest of PackBits, indices, and PackBits of the XOR with the
 * client's old tile as RGB332, or with its old picture dy rows further down.
 * Into out; its size, or 0 if that is not below limit. ptile holds the
 * tile's planes and keeps them; pwork and pold are scratch, three planes'
 * worth each. */
static LONG lossy_tile(LONG px, LONG py, LONG tw, LONG th, BOOL had, LONG dy, LONG limit, UBYTE *out,
                       LONG *pmethod)
{
    LONG n = tw * th, best, size, ihead, irows, k, p, yy, plane = ref_w * ref_h;
    UBYTE *q = pwork, *qold = pwork + n, *x = pwork + 2 * n, *spare = pold + n;

    planes_to_332(ptile, n, q);
    best = packbits(q, n, out);
    *pmethod = 64 | 1;
    if (best >= n) {
        memcpy(out, q, n);
        best = n, *pmethod = 64;
    }
    if ((irows = index_tile(q, tw, th, pold, &ihead)) && ihead + PB_MIN(irows) < best &&
        (size = ihead + packbits(pold + ihead, irows, spare)) < best) {
        memcpy(out, pold, ihead);
        memcpy(out + ihead, spare, size - ihead);
        best = size, *pmethod = 64 | 16 | 1;
    }
    if (had && PB_MIN(n) < best) {
        chunky_bytes(ref, px, py, tw, th, pold);
        planes_to_332(pold, n, qold);
        for (k = 0; k < n; k++)
            x[k] = q[k] ^ qold[k];
        if ((size = packbits(x, n, pold)) < best) {
            memcpy(out, pold, size);
            best = size, *pmethod = 64 | 2;
        }
    }
    if (dy && PB_MIN(n) + 2 < best) {  /* scrolled */
        UBYTE *o = pold;
        for (p = 0; p < 3; p++)
            for (yy = 0; yy < th; yy++, o += tw) {
                LONG sy = py + yy + dy;
                if (sy < 0 || sy >= ref_h)
                    memset(o, 0, tw);
                else
                    memcpy(o, ref + p * plane + sy * ref_w + px, tw);
            }
        planes_to_332(pold, n, qold);
        for (k = 0; k < n; k++)
            x[k] = q[k] ^ qold[k];
        if ((size = packbits(x, n, pold + 2) + 2) < best) {
            be16(pold, (UWORD)dy);
            memcpy(out, pold, size);
            best = size, *pmethod = 64 | 2 | 8;
        }
    }
    return best < limit ? best : 0;
}

/* Every way we know for the tile at px, py, the shortest wins: its size, and
 * in *pmethod and *pb how it went and which penc() holds it. had: the client
 * has the old tile in ref; dy: it scrolled by that much, 0 for not. A way that
 * cannot beat the best so far (PB_MIN) is not tried. In full colour the same
 * ways run over the three planes; a tile of more than 16 colours may then go
 * as RGB332 when the frame allows that and it saves a quarter. */
static LONG chunky_tile(LONG px, LONG py, LONG tw, LONG th, BOOL had, LONG dy, LONG *pmethod, LONG *pb)
{
    LONG raw, best, size, method, k, b = 0, ihead, irows, n = tw * th, p, plane = ref_w * ref_h;

    raw = chunky_bytes(cur, px, py, tw, th, ptile);
    if ((irows = pix == 1 ? index_tile(ptile, tw, th, pold, &ihead)
                          : index_tile3(ptile, tw, th, pold, &ihead, pwork))) {
        /* A few colours: indices win nine times out of ten, so the full
         * bytes don't even get a PackBits pass. Saves the slow CPUs half. */
        UBYTE *o = penc(0);
        memcpy(o, pold, ihead);
        best = ihead + packbits(pold + ihead, irows, o + ihead);
        method = 1 | 16;
        if (!frame_light && ihead + PB_MIN(irows) < best) {
            o = penc(1 - b);
            memcpy(o, pold, ihead);
            xor_rows(pold + ihead, pwork, irows / th, th);
            if ((size = ihead + packbits(pwork, irows, o + ihead)) < best)
                best = size, method = 1 | 4 | 16, b = 1 - b;
        }
    } else {
        best = packbits(ptile, raw, penc(0));
        method = 1;
        if (!frame_light && best > raw / 4) {  /* as for planar: only where there is room to win */
            for (p = 0; p < pix; p++)
                xor_rows(ptile + p * n, pwork + p * n, tw, th);
            if ((size = packbits(pwork, raw, penc(1 - b))) < best)
                best = size, method = 1 | 4, b = 1 - b;
        }
    }
    if (had && !frame_light && PB_MIN(raw) < best) {  /* the client has the old tile */
        ULONG *a = (ULONG *)pwork, *c = (ULONG *)ptile, *o = (ULONG *)pold;
        chunky_bytes(ref, px, py, tw, th, pold);
        for (k = (raw + 3) >> 2; k > 0; k--)
            *a++ = *c++ ^ *o++;
        if ((size = packbits(pwork, raw, penc(1 - b))) < best)
            best = size, method = 2, b = 1 - b;
    }
    if (dy && PB_MIN(raw) + 2 < best) {  /* scrolled */
        ULONG *a = (ULONG *)pwork, *c = (ULONG *)ptile, *ol = (ULONG *)pold;
        UBYTE *o = pold;
        LONG yy;
        for (p = 0; p < pix; p++)
            for (yy = 0; yy < th; yy++, o += tw) {
                LONG sy = py + yy + dy;
                if (sy < 0 || sy >= ref_h)
                    memset(o, 0, tw);
                else
                    memcpy(o, ref + p * plane + sy * ref_w + px, tw);
            }
        for (k = (raw + 3) >> 2; k > 0; k--)
            *a++ = *c++ ^ *ol++;
        if ((size = packbits(pwork, raw, penc(1 - b) + 2) + 2) < best) {
            be16(penc(1 - b), (UWORD)dy);
            best = size, method = 2 | 8, b = 1 - b;
        }
    }
    if (best >= raw) {
        memcpy(penc(b), ptile, raw);
        best = raw, method = 0;
    }
    if (pix == 3 && lossy_ok && !irows) {
        LONG lm;
        if ((size = lossy_tile(px, py, tw, th, had, dy, best - best / 4, penc(1 - b), &lm)))
            best = size, method = lm, b = 1 - b;
    }
    *pmethod = method;
    *pb = b;
    return best;
}

/* Would the tile at px, py look the same as RGB332 in cur and ref? A tile the
 * client has as RGB332 needs nothing new in a lossy frame then. */
static BOOL same_332(LONG px, LONG py, LONG tw, LONG th)
{
    LONG plane = ref_w * ref_h, p, y, i, at;

    for (p = 0; p < 3; p++) {
        const UBYTE *q = to332_at + 256 * p;
        for (y = 0, at = p * plane + py * ref_w + px; y < th; y++, at += ref_w)
            for (i = 0; i < tw; i++)
                if (q[cur[at + i]] != q[ref[at + i]])
                    return FALSE;
    }
    return TRUE;
}

/* The tile at px, py is out: ref becomes what the client has. As RGB332,
 * that is cur through RGB332 and back, and the tile stays LOSSY unless that
 * changed nothing. */
static void sent(LONG t, LONG px, LONG py, LONG tw, LONG th)
{
    LONG plane = ref_w * ref_h, p, y, i, at;

    if (!(valid[t] & LOSSY)) {
        for (p = 0; p < pix; p++)
            for (y = 0, at = p * plane + py * ref_w + px; y < th; y++, at += ref_w)
                memcpy(ref + at, cur + at, tw);
    } else {
        for (p = 0; p < 3; p++) {
            const UBYTE *q = to332_at + 256 * p, *e = from332 + 256 * p;
            for (y = 0, at = p * plane + py * ref_w + px; y < th; y++, at += ref_w)
                for (i = 0; i < tw; i++)
                    ref[at + i] = e[q[cur[at + i]]];
        }
        if (!differs(px, py, tw, th))
            valid[t] &= ~LOSSY;
    }
    valid[t] = (valid[t] & ~(SEND | DIFF)) | 1;
}

/* Does the client need tile tx, ty, as far as cur goes? */
static BOOL due(LONG tx, LONG ty)
{
    UBYTE v = valid[ty * cols + tx];
    LONG px = tx * TILE, py = ty * TILE;

    if (!(v & 1))
        return TRUE;
    if (!(v & LOSSY))
        return (v & DIFF) != 0;
    /* In a lossy frame only if it changed as RGB332. */
    return !lossy_ok || ((v & DIFF) && !same_332(px, py, px + TILE < ref_w ? TILE : ref_w - px,
                                                 py + TILE < ref_h ? TILE : ref_h - py));
}

static BOOL frame_chunky(BOOL force, LONG x, LONG y, LONG w, LONG h)
{
    struct Screen *scr;
    ULONG lock, since;
    LONG sw, sh, x1, y1, tx, ty, tx1, ty1, n = 0, i, dy, mx, my;
    UBYTE head[12];
    UWORD *order = NULL;
    BOOL known = cconn == conn_serial || (client_id && owner == client_id);

    if (!known)
        force = TRUE;
    x1 = w ? x + w : 0x7FFF;
    y1 = h ? y + h : 0x7FFF;
    head[0] = 2, head[1] = 8, head[2] = 0, head[3] = 0;
    if (!grab(force, x, y, x1, y1, &sw, &sh) ||
        !(order = AllocVec(cols * rows * sizeof(UWORD), MEMF_ANY))) {
        be16(head + 4, 0), be16(head + 6, 0), be32(head + 8, 0);
        return put(head, 12) && flush();
    }
    if (pix == 3)  /* format 3: full colour; without the memory for it, 2 */
        head[0] = 3, head[1] = 24;
    if (x1 > sw) x1 = sw;
    if (y1 > sh) y1 = sh;
    if (ahead())
        want_region(x, y, x1, y1);  /* the reader gets them fresh for next time */
    tx1 = (x1 - 1) / TILE, ty1 = (y1 - 1) / TILE;
    for (ty = y / TILE; ty <= ty1 && x < x1 && y < y1; ty++)
        for (tx = x / TILE; tx <= tx1; tx++)
            if (force || due(tx, ty))
                valid[ty * cols + tx] |= SEND;
    lock = LockIBase(0);
    scr = IntuitionBase->FirstScreen;
    mx = scr->MouseX, my = scr->MouseY;
    UnlockIBase(lock);
    if (x < x1 && y < y1)
        n = order_tiles(valid, cols, order, x / TILE, y / TILE, tx1, ty1, mx, my);
    frame_tiles = n;
    be16(head + 4, sw), be16(head + 6, sh), be32(head + 8, n);
    if (!put(head, 12))
        goto fail;
    dy = force || frame_light ? 0 : chunky_find_dy(order, n);
    since = now_ms();
    for (i = 0; i < n; i++) {
        LONG t = order[i], ttx = t % cols, px = ttx * TILE, py = (t / cols) * TILE;
        LONG tw = px + TILE < sw ? TILE : sw - px, th = py + TILE < sh ? TILE : sh - py;
        LONG best, method, b;
        BOOL had = !force && (valid[t] & 1);
        UBYTE *data;

        best = chunky_tile(px, py, tw, th, had, had && dy && chunky_shift_ok(ttx, py, th, dy) ? dy : 0,
                           &method, &b);
        if (method & 64)
            valid[t] |= LOSSY;
        else
            valid[t] &= ~LOSSY;
        data = pack_tile(penc(b), &best, &method);
        be16(tile_buf, px);
        be16(tile_buf + 2, py);
        be16(tile_buf + 4, tw);
        be16(tile_buf + 6, th);
        tile_buf[8] = method;
        be32(tile_buf + 9, best);
        if (!put(tile_buf, 13) || !put(data, best))
            goto fail;
        if (out_len >= SEND_EARLY || (waited && now_ms() - since >= SEND_EARLY_MS)) {
            if (!flush())
                goto fail;
            since = now_ms();
        }
        if (!sneak_input())
            goto fail;
    }
    /* All out: ref becomes the client's picture, now and not earlier, so the
     * shifted rows and the old tiles came from the old one. */
    for (i = 0; i < n; i++) {
        LONG t = order[i], px = (t % cols) * TILE, py = (t / cols) * TILE;
        sent(t, px, py, px + TILE < sw ? TILE : sw - px, py + TILE < sh ? TILE : sh - py);
    }
    cconn = conn_serial;
    owner = client_id;
    FreeVec(order);
    return flush();
fail:
    clear_marks();
    cconn = owner = 0;  /* half a frame out: start over next time */
    FreeVec(order);
    return FALSE;
}

/* ---- waiting for a change ------------------------------------------------ */

/* FRAME_WAIT (FRAME arg 128, protocol 8): instead of answering "nothing new"
 * amigentd looks on until there is something, for WAIT_MS at most. It looks in
 * steps of a few tile rows: the tiles round the pointer, then the rest of the
 * region, going on where the last step stopped, also over the end of a wait
 * that input cut short. Marks of tiles found stay in valid[] and pvalid[].
 *
 * Between steps it listens to the client and rests, so that looking takes no
 * more than wait_duty() percent of the Amiga's time. What it cost to pack the
 * last frame counts as well: a screen that never stands still must not take
 * the CPU away from the program that moves it.
 *
 * That holds when another program wants the CPU. While someone is at work and
 * nobody does, a rest ends after FREE_REST_MS: the reader process, far down in
 * priority, says so when it gets to run (rest_free()). */
#define FRAME_WAIT 128
#define WAIT_MS 1000
#define STEP_MS 6         /* look this long before listening to the client again */
#define BURST_MS 16       /* and this long before a rest */
#define PASS_REST_MS 15   /* at least, once all of the region was seen */
#define FREE_REST_MS 4    /* the shortest rest, when the CPU has nothing else to do */
#define FREE_PLANAR_MS 20 /* and on a planar screen: asking costs a slow CPU something as well */
#define GLANCE_MS 8       /* while the mouse or a key is in use, rests are cut by glances round the pointer */
#define GLANCE_SHARE 8    /* and no more often than this many times what one takes */
#define PACK_REST_MS (shown_as == 1 ? 500 : 150)  /* at most, after a frame; a slow CPU packs long */
#define PACK_DUTY 40      /* percent of the time that packing may take */
#define DRIVEN_MS 2000    /* input this recent: someone is at work */
#define BUSY_TILES 24     /* or this many changed tiles in that time: more than clocks and cursors */
#define DOZE_MS 15000     /* nothing for this long */
#define SLOW_ROUND_MS 150 /* all of a graphics card screen takes longer: a slow bus */
static LONG look_at;      /* tile row the round goes on with */
static LONG row_cost;     /* ticks a full row took, smoothed */
static ULONG busy_ms;     /* when the screen was last busy by BUSY_TILES */
static ULONG count_ms;    /* since when tiles are counted for that */
static LONG count_tiles;
static ULONG look_ticks;  /* looking and packing not rested for yet */
static ULONG rest_from, rest_ms;  /* no new step until rest_ms after rest_from */
static ULONG acted_ms;    /* the last input but a move without a button */
static ULONG glance_ms, glance_next;  /* when the last one was, and how long until the next */
static BOOL anew;         /* another screen or client: the frame has to look for itself */

static BOOL driven(void)
{
    return input_ms && now_ms() - input_ms < DRIVEN_MS;
}

/* Milliseconds since input or a busy screen. */
static ULONG quiet_ms(void)
{
    ULONG ms = now_ms(), since = busy_ms ? ms - busy_ms : DOZE_MS;

    return input_ms && ms - input_ms < since ? ms - input_ms : since;
}

/* Milliseconds a round of the whole screen takes, without the rests. */
static LONG round_ms(void)
{
    return row_cost * (shown_as == 1 ? prows : rows) / (LONG)(tick_khz ? tick_khz : 1);
}

/* Slow reads keep the bus from everyone else as well. Read the old way, a
 * screen that takes long may as well be short of CPU. */
static BOOL slow_bus(void)
{
    return shown_as == 2 && round_ms() > (raw_live ? SLOW_ROUND_MS : 3 * SLOW_ROUND_MS);
}

/* The share of the Amiga's time, in percent, that looking and packing may
 * take: two fifths while someone is at work. Later a quarter, then a tenth,
 * or as much more as a round in half a second, then in a second, takes; never
 * over half and a quarter. */
static LONG wait_duty(void)
{
    ULONG since = quiet_ms();
    LONG duty = PACK_DUTY, need = round_ms();

    if (shown_as == 1) {  /* ten rounds a second while something happens, later fewer */
        ULONG acted = acted_ms ? now_ms() - acted_ms : DOZE_MS, busy = busy_ms ? now_ms() - busy_ms : DOZE_MS;

        since = acted < busy ? acted : busy;
        duty = since < DRIVEN_MS ? need : since < DOZE_MS ? need * 4 / 10 : need / 4;
        return duty < 4 ? 4 : duty > PACK_DUTY ? PACK_DUTY : duty;
    }
    if (since >= DOZE_MS)
        duty = need < 100 ? 10 : need > 250 ? 25 : need / 10;
    else if (since >= DRIVEN_MS)
        duty = need < 125 ? 25 : need > 250 ? 50 : need / 5;
    if (slow_bus())
        duty = duty > 20 ? duty / 2 : 10;
    return duty;
}

/* A rest for the work done since the last one, at least least and at most most ms. */
static void rest(ULONG least, ULONG most, LONG duty)
{
    ULONG ms = look_ticks / (tick_khz ? tick_khz : 1) * (100 - duty) / duty;

    look_ticks = 0;
    rest_ms = ms < least ? least : ms > most ? most : ms;
    rest_from = now_ms();
}

static LONG rest_left(void)
{
    ULONG gone = now_ms() - rest_from;

    if (gone >= rest_ms)
        rest_ms = 0;
    return rest_ms ? rest_ms - gone : 0;
}

/* Reads tiles tx0..tx1 of row ty and tells whether one of them is due. */
static BOOL look_row(struct Screen *scr, BOOL planar, LONG ty, LONG tx0, LONG tx1)
{
    LONG tx, run;

    if (planar) {
        /* A fourth of the pixel rows each time, in turn. What people look at is
         * taller than that and shows at once, a lone line by the fourth look; and
         * a 68000 has four times as many looks for its time. */
        static UBYTE turn[32];
        LONG at = turn[ty & 31]++;

        scan_changes(scr->RastPort.BitMap, ty, tx0, tx1, (at & 1) << 1 | (at >> 1 & 1), LOOK_ROWS);
        for (tx = tx0; tx <= tx1; tx++)
            if (!(pvalid[ty * pcols + tx] & 1) || (pvalid[ty * pcols + tx] & DIFF))
                return TRUE;
        return FALSE;
    }
    if (zz.live) {  /* the card has looked: only what it says changed */
        for (tx = tx0; tx <= tx1; tx++) {
            for (run = tx; run <= tx1 && !stamp[ty * cols + run]; run++)
                ;
            if (run > tx) {
                read_tiles(scr, ty, tx, run - 1);
                tx = run - 1;
            }
        }
    } else
        read_tiles(scr, ty, tx0, tx1);
    for (tx = tx0; tx <= tx1; tx++)
        if (due(tx, ty))
            return TRUE;
    return FALSE;
}

/* One step over tile rows ty0..ty1, columns tx0..tx1: TRUE when the client has
 * something to get. nearby: only round the pointer. *round: the region's end
 * was reached. Once a row has news, the rows next to it are read until one has
 * none, so a window comes in one piece and not row by row. */
static BOOL look_step(struct Screen *scr, BOOL planar, BOOL nearby, LONG tx0, LONG ty0, LONG tx1, LONG ty1,
                      BOOL *round)
{
    LONG px = scr->MouseX / TILE, py = scr->MouseY / TILE, ty, n, lo = -1, hi = -1;
    LONG x0 = px - 1 > tx0 ? px - 1 : tx0, x1 = px + 1 < tx1 ? px + 1 : tx1;
    ULONG start = tick(), at;

    for (ty = py - 1 > ty0 ? py - 1 : ty0; ty <= py + 1 && ty <= ty1 && x0 <= x1; ty++)
        if (look_row(scr, planar, ty, x0, x1)) {
            if (lo < 0)
                lo = ty;
            hi = ty;
        }
    *round = FALSE;
    if (lo < 0 && nearby)
        return FALSE;
    if (look_at < ty0 || look_at > ty1)
        look_at = ty0;
    for (n = ty1 - ty0 + 1; lo < 0 && n > 0; n--) {
        ty = look_at;
        look_at = ty < ty1 ? ty + 1 : ty0;
        if (ty == ty1)
            *round = TRUE;
        at = tick();
        if (look_row(scr, planar, ty, tx0, tx1))
            lo = hi = ty;
        if (tx0 == 0 && tx1 + 1 == (planar ? pcols : cols))
            row_cost = (3 * row_cost + (LONG)(tick() - at)) / 4;
        if (tick() - start >= STEP_MS * tick_khz)
            break;
    }
    if (lo < 0)
        return FALSE;
    for (ty = lo; n == ty1 - ty0 + 1 && ty <= hi; ty++)  /* found round the pointer: all of those rows */
        look_row(scr, planar, ty, tx0, tx1);
    while (hi < ty1 && look_row(scr, planar, hi + 1, tx0, tx1))
        hi++;
    while (lo > ty0 && look_row(scr, planar, lo - 1, tx0, tx1))
        lo--;
    return TRUE;
}

/* A step on whatever is in front. Another screen, size or palette than the
 * client has is news too. */
static BOOL look(BOOL nearby, LONG x, LONG y, LONG w, LONG h, BOOL *round)
{
    struct Screen *scr, *was = seen;
    ULONG lock;
    LONG x1 = w ? x + w : 0x7FFF, y1 = h ? y + h : 0x7FFF, colours;
    APTR pic = ref, view = view_was;
    BOOL news = TRUE;

    *round = anew = TRUE;
    lock = LockIBase(0);
    scr = pictured();
    if (planar_ok(scr) && !planar_poor) {
        struct BitMap *bm = scr->RastPort.BitMap;

        if (shown_as == 1 && pref && scr->Width == pw && scr->Height == ph && bm == pbm &&
            bm_depth(bm) == (ULONG)pdepth && (nearby || !planar_palette(scr, &colours)) &&
            (pconn == conn_serial || (client_id && powner == client_id))) {
            if (x1 > pw) x1 = pw;
            if (y1 > ph) y1 = ph;
            anew = FALSE;
            news = x < x1 && y < y1 && look_step(scr, TRUE, nearby, x / TILE, y / TILE,
                                                 (x1 - 1) / TILE, (y1 - 1) / TILE, round);
        }
        UnlockIBase(lock);
        return news;
    }
    UnlockIBase(lock);
    if (shown_as != 2)
        return TRUE;
    ObtainSemaphore(&picture);
    if (!(scr = front(&lock)))
        news = FALSE;  /* no memory: the empty answer can wait */
    else {
        if (pic && pic == ref && was == seen && view == view_was &&
            (cconn == conn_serial || (client_id && owner == client_id))) {
            if (x1 > ref_w) x1 = ref_w;
            if (y1 > ref_h) y1 = ref_h;
            news = anew = FALSE;
            if (x < x1 && y < y1) {
                zz_sync(scr, FALSE);
                news = look_step(scr, FALSE, nearby, x / TILE, y / TILE,
                                 (x1 - 1) / TILE, (y1 - 1) / TILE, round);
            }
        }
        UnlockIBase(lock);
    }
    ReleaseSemaphore(&picture);
    return news;
}

/* May this rest end early when the CPU is free? Not while the bus is what is
 * short, and not for a screen nobody works with. */
static BOOL rest_free(void)
{
    return cpu_free >= 0 && reader && !(shown_as == 2 && zz.live) && !slow_bus() && quiet_ms() < DRIVEN_MS;
}

/* Up to ms milliseconds asleep, or until the client or a newcomer sends
 * something; probe: or until the CPU has nothing else to do, which ends the
 * rest. FALSE when the connection is to end, as in ready(). */
static BOOL doze(LONG ms, BOOL probe)
{
    struct timeval tv;
    fd_set r;
    ULONG sigs = SIGBREAKF_CTRL_C | rexx_signal() | cx_signal(), spare = probe ? 1UL << cpu_free : 0;
    LONG n, top;

    if (probe) {
        SetSignal(0, spare);
        Signal(reader, SIGBREAKF_CTRL_E);
        sigs |= spare;
    }
    tv.tv_secs = ms / 1000;
    tv.tv_micro = ms % 1000 * 1000;
    FD_ZERO(&r);
    FD_SET(client, &r);
    top = watch(&r, client);
    n = WaitSelect(top + 1, &r, NULL, NULL, &tv, &sigs);
    if (sigs & SIGBREAKF_CTRL_C)
        quit = TRUE;
    if (sigs & rexx_signal())
        rexx_messages();
    if (sigs & cx_signal())
        cx_messages();
    if (sigs & spare)
        rest_ms = 0;
    if (quit || (n < 0 && !sigs))
        return FALSE;
    if (n <= 0)
        return TRUE;
    if (newcomers(&r))
        return FALSE;
    return !FD_ISSET(client, &r) || sneak_input();
}

/* Nothing new on the planar screen the client has: the frame's head and no tiles,
 * without going over the screen again. */
static BOOL nothing_new(void)
{
    UBYTE head[12];

    memset(head, 0, sizeof(head));
    head[0] = 1;
    head[1] = pdepth;
    head[2] = pflags;
    be16(head + 4, pw);
    be16(head + 6, ph);
    frame_tiles = 0;
    return put(head, sizeof(head)) && flush();
}

/* Looks until the region has news, the client sends something, a pause begins
 * or WAIT_MS are over. FALSE when the connection is to end. */
static BOOL wait_change(LONG x, LONG y, LONG w, LONG h, BOOL *found)
{
    ULONG start = now_ms(), at;
    LONG left, nap;
    BOOL round, news, probe, glance;

    anew = *found = FALSE;
    while (!pause_left()) {
        nap = rest_left();
        /* On a planar screen the pointer is a sprite: moving it alone changes nothing. */
        glance = driven() && !slow_bus() && (shown_as != 1 || now_ms() - acted_ms < DRIVEN_MS);
        at = tick();
        /* Even during a rest a glance round the pointer, if it is in use. */
        news = (!nap || (glance && now_ms() - glance_ms >= glance_next)) && look(nap > 0, x, y, w, h, &round);
        at = tick() - at;
        look_ticks += at;
        if (nap && at > tick_khz / 8) {  /* it did look */
            glance_ms = now_ms();
            glance_next = GLANCE_SHARE * at / tick_khz;
            if (glance_next < GLANCE_MS)
                glance_next = GLANCE_MS;
        }
        if (news) {
            *found = TRUE;
            return TRUE;
        }
        if (!sneak_input())
            return FALSE;
        left = WAIT_MS - (LONG)(now_ms() - start);
        if (in_have || nacks || left <= 0)
            return TRUE;
        if (!nap && (round || look_ticks >= BURST_MS * tick_khz)) {
            rest(round ? PASS_REST_MS : 1, WAIT_MS, wait_duty());
            nap = rest_left();
        }
        probe = FALSE;
        if (nap && rest_free()) {
            LONG least = (shown_as == 1 ? FREE_PLANAR_MS : FREE_REST_MS) - (LONG)(now_ms() - rest_from);
            if (least > 0)
                nap = nap < least ? nap : least;
            else
                probe = TRUE;
        }
        if (glance && nap > (LONG)glance_next)
            nap = glance_next ? glance_next : GLANCE_MS;
        if (!doze(nap < left ? nap : left, probe))
            return FALSE;
        if (in_have || nacks)
            return TRUE;
    }
    return TRUE;
}

/* The frame after a wait. What it took to pack, without the time the line was
 * full, is rested for before the next round: the program that draws all this
 * needs the CPU too. When nothing else does, rest_free() ends the rest. */
static BOOL frame_waited(BOOL ext, LONG x, LONG y, LONG w, LONG h)
{
    ULONG at;
    BOOL ok, found;

    if (!wait_change(x, y, w, h, &found))
        return FALSE;
    if (pause_left())
        x = y = 0x7FFF, w = h = 1;  /* off screen: nothing is read */
    else if (!found && !anew && shown_as == 1)
        return nothing_new();
    at = tick();
    idle_ticks = 0;
    waited = !anew;
    ok = frame_planar(FALSE, ext, x, y, w, h);
    waited = FALSE;
    if (now_ms() - count_ms > DRIVEN_MS)
        count_ms = now_ms(), count_tiles = 0;
    if ((count_tiles += frame_tiles) >= BUSY_TILES)
        busy_ms = now_ms();
    at = tick() - at - idle_ticks;
    look_ticks += at;
    if (look_ticks >= BURST_MS * tick_khz)
        rest(1, PACK_REST_MS, slow_bus() ? PACK_DUTY / 2 : PACK_DUTY);
    return ok;
}

/* A frame that does not wait. The next wait rests for it as well. */
static BOOL frame_asked(BOOL force, BOOL ext, LONG x, LONG y, LONG w, LONG h)
{
    ULONG at = tick();
    BOOL ok;

    idle_ticks = 0;
    ok = frame_planar(force, ext, x, y, w, h);
    look_ticks += tick() - at - idle_ticks;
    if (look_ticks >= BURST_MS * tick_khz)
        rest(1, PACK_REST_MS, slow_bus() ? PACK_DUTY / 2 : PACK_DUTY);
    return ok;
}

static BOOL info(void)
{
    UBYTE msg[8];
    ULONG lock;

    lock = LockIBase(0);
    be16(msg, pictured()->Width);
    be16(msg + 2, pictured()->Height);
    UnlockIBase(lock);
    be16(msg + 4, TILE);
    be16(msg + 6, pause_left());  /* protocol 4; was always 0 before */
    return put(msg, 8) && flush();
}

/* ---- protocol 2: screens, true colour, user interface ------------------ */

/* A growing reply buffer for the variable length answers. */
struct text {
    UBYTE *buf;
    ULONG len, size;
    BOOL broke;
};

static void t_add(struct text *t, const void *data, ULONG n)
{
    if (t->broke)
        return;
    if (t->len + n > t->size) {
        ULONG size = t->size ? t->size : 4096;
        UBYTE *bigger;
        while (size < t->len + n)
            size *= 2;
        if (!(bigger = AllocVec(size, MEMF_ANY))) {
            t->broke = TRUE;
            return;
        }
        if (t->buf) {
            CopyMem(t->buf, bigger, t->len);
            FreeVec(t->buf);
        }
        t->buf = bigger;
        t->size = size;
    }
    CopyMem((APTR)data, t->buf + t->len, n);
    t->len += n;
}

static void t_chr(struct text *t, char c)
{
    t_add(t, &c, 1);
}

/* A name or label: tabs and line ends become spaces; underscores go if marks is set. */
static void t_str(struct text *t, const UBYTE *s, BOOL marks)
{
    LONG n;

    for (n = 0; s && *s && n < 256; s++, n++) {
        if (marks && *s == '_' && s[1] && s[1] != '_')
            continue;
        t_chr(t, *s == '\t' || *s == '\n' || *s == '\r' ? ' ' : *s);
    }
}

static void t_num(struct text *t, LONG v)
{
    char d[12];
    LONG n = 0;
    ULONG u = v < 0 ? -v : v;

    if (v < 0)
        t_chr(t, '-');
    do
        d[n++] = '0' + u % 10;
    while (u /= 10);
    while (n)
        t_chr(t, d[--n]);
}

static void t_hex(struct text *t, ULONG v)
{
    LONG i;

    for (i = 28; i >= 0; i -= 4)
        t_chr(t, "0123456789abcdef"[v >> i & 15]);
}

static void t_tab(struct text *t)
{
    t_chr(t, '\t');
}

/* u32 length, then the text. */
static BOOL send_text(struct text *t)
{
    UBYTE head[4];
    BOOL ok;

    if (t->broke)
        t->len = 0;
    be32(head, t->len);
    ok = put(head, 4) && put(t->buf, t->len) && flush();
    FreeVec(t->buf);
    return ok;
}

static const UBYTE *screen_title(struct Screen *s)
{
    return s->DefaultTitle ? s->DefaultTitle : s->Title;
}

/* Whether vp is one of the view's viewports and not hidden; under LockIBase. */
static BOOL in_view(struct View *v, struct ViewPort *vp)
{
    struct ViewPort *p;
    WORD n = 0;

    for (p = v ? v->ViewPort : NULL; p && n < 256; p = p->Next, n++)
        if (p == vp)
            return !(vp->Modes & VP_HIDE);
    return FALSE;
}

/* The display database's name of a mode, "PAL:HighRes Laced" or a card's own;
 * 0 bytes where it has none. Each name is at most 31 characters plus a NUL. */
static UWORD mode_name(ULONG mode, UBYTE *out)
{
    struct NameInfo ni;
    UWORD n = 0;

    if (mode != INVALID_ID && GetDisplayInfoData(NULL, (UBYTE *)&ni, sizeof(ni), DTAG_NAME, mode) > 0)
        while (n < DISPLAYNAMELEN - 1 && ni.Name[n] >= ' ')
            out[n] = ni.Name[n], n++;
    return n;
}

/* modes: from 1.6.0 (arg 1), every screen sets 0x2000 and adds its mode ID and
 * the mode's name after its title. An older amigentd ignores the arg. */
static BOOL screens(BOOL modes)
{
    struct text t = {0};
    struct Screen *s;
    struct View *shown;
    ULONG lock;
    UBYTE b[16] = {0}, name[DISPLAYNAMELEN];
    UWORD count = 0, all;
    BOOL ok, chip = FALSE;

    t_add(&t, b, 2);  /* count, filled in below */
    lock = LockIBase(0);
    /* What the chipset puts out is GfxBase->ActiView. Intuition's own is ViewLord;
     * anything else is a program's LoadView. A copper list poked straight into
     * the hardware leaves ActiView alone and can't be seen from here. */
    shown = GfxBase->ActiView;
    all = 0x8000;  /* these display bits are filled in */
    if (shown != &IntuitionBase->ViewLord) all |= 0x4000;
    if (program_view(IntuitionBase->FirstScreen)) all |= 0x1000;  /* 1.8.0: and the picture is that view */
    if (modes) all |= 0x2000;
    for (s = IntuitionBase->FirstScreen; s; s = s->NextScreen) {
        const UBYTE *title = screen_title(s);
        UWORD flags = all, n = title ? strlen((const char *)title) : 0;
        BOOL rtg = is_rtg(s);
        if (s == IntuitionBase->FirstScreen) flags |= 1;
        if ((s->Flags & SCREENTYPE) == WBENCHSCREEN) flags |= 2;
        if (rtg) flags |= 4;
        if (GetVPModeID(&s->ViewPort) & HAM_KEY) flags |= 8;
        if (!rtg && in_view(shown, &s->ViewPort)) {
            flags |= 32;  /* its ViewPort is in the view on display */
            if (!chip) flags |= 16;  /* the frontmost of those: what the chipset shows */
            chip = TRUE;
        }
        be32(b, (ULONG)s);
        be16(b + 4, s->Width);
        be16(b + 6, s->Height);
        be16(b + 8, bm_depth(s->RastPort.BitMap));
        be16(b + 10, flags);
        be16(b + 12, n);
        t_add(&t, b, 14);
        t_add(&t, title, n);
        if (modes) {
            ULONG mode = GetVPModeID(&s->ViewPort);
            n = mode_name(mode, name);
            be32(b, mode);
            b[4] = n;
            t_add(&t, b, 5);
            t_add(&t, name, n);
        }
        count++;
    }
    UnlockIBase(lock);
    if (t.broke) {
        FreeVec(t.buf);
        be16(b, 0);
        return put(b, 2) && flush();
    }
    be16(t.buf, count);
    ok = put(t.buf, t.len) && flush();
    FreeVec(t.buf);
    return ok;
}

static struct Screen *open_screen(ULONG handle)
{
    struct Screen *s;
    ULONG lock;

    lock = LockIBase(0);
    for (s = IntuitionBase->FirstScreen; s && (ULONG)s != handle; s = s->NextScreen)
        ;
    UnlockIBase(lock);
    return s;
}

/* ScreenToFront waits for Intuition, which holds it back while a menu is open,
 * for as long as that may be. So a helper process waits instead of us. */
static void AMIGENT_SAVEDS front_main(void)
{
    struct Screen *s;

    Wait(SIGBREAKF_CTRL_F);
    if ((s = open_screen((ULONG)FindTask(NULL)->tc_UserData)))
        ScreenToFront(s);
    Forbid();
    children--;
    Signal(server, 1UL << chan_gone);
}

/* Only a screen that is still in the list gets brought to the front. */
static BOOL screen_front(ULONG handle)
{
    struct Process *proc;

    if (!open_screen(handle))
        return reply(1);
    Forbid();
    children++;
    Permit();
    proc = CreateNewProcTags(NP_Entry, (ULONG)front_main, NP_Name, (ULONG)"amigentd front",
                             NP_Priority, 0, NP_StackSize, 4096, TAG_END);
    if (!proc) {
        Forbid();
        children--;
        Permit();
        return reply(1);
    }
    proc->pr_Task.tc_UserData = (APTR)handle;
    Signal(&proc->pr_Task, SIGBREAKF_CTRL_F);
    input_ms = now_ms();  /* what was read before shows another screen */
    return reply(0);
}

/* ---- what holds input back: menus and popups ------------------------- */

#define PROBE_MS 400  /* a helper that takes longer counts as held up */
static BYTE probe_sig = -1;  /* a probe helper is done */
static volatile BOOL held_waiting;

/* Waits until *flag is clear, at most ms. */
static void wait_flag(volatile BOOL *flag, LONG ms)
{
    ULONG end = now_ms() + ms;
    LONG left;

    while (*flag && (left = (LONG)(end - now_ms())) > 0)
        wait_ms(left, 1UL << probe_sig);
}

static void helper_done(volatile BOOL *flag)
{
    Forbid();
    *flag = FALSE;
    children--;
    Signal(server, 1UL << probe_sig | 1UL << chan_gone);
}

/* A ScreenToFront of the screen in front changes nothing, and comes back at
 * once unless Intuition holds back new windows and screens. */
static void AMIGENT_SAVEDS held_main(void)
{
    struct Screen *s;

    Wait(SIGBREAKF_CTRL_F);
    if ((s = open_screen((ULONG)FindTask(NULL)->tc_UserData)))
        ScreenToFront(s);
    helper_done(&held_waiting);
}

static BOOL start_helper(volatile BOOL *flag, void (*entry)(void), const char *name, APTR data)
{
    struct Process *proc;

    if (probe_sig < 0)
        return FALSE;
    SetSignal(0, 1UL << probe_sig);
    Forbid();
    children++;
    *flag = TRUE;
    Permit();
    proc = CreateNewProcTags(NP_Entry, (ULONG)entry, NP_Name, (ULONG)name, NP_Priority, 0,
                             NP_StackSize, 4096, TAG_END);
    if (!proc) {
        Forbid();
        children--;
        *flag = FALSE;
        Permit();
        return FALSE;
    }
    proc->pr_Task.tc_UserData = data;
    Signal(&proc->pr_Task, SIGBREAKF_CTRL_F);
    return TRUE;
}

/* Is Intuition holding up input? 'm': a menu is open (or a window is being
 * dragged), which locks the screen's layers. 'h': new windows and screens
 * wait, as behind the popup a short right click leaves on a Directory Opus
 * desktop, without any lock to see. 0: neither. */
static char held(void)
{
    struct Screen *s;
    ULONG lock, handle = 0;
    LONG i;
    BOOL free_ = FALSE;

    for (i = 0; i < 3 && !free_; i++) {
        if (i)
            Delay(1);
        lock = LockIBase(0);
        s = IntuitionBase->FirstScreen;
        handle = (ULONG)s;
        if (!s || AttemptSemaphore(&s->LayerInfo.Lock)) {
            if (s)
                ReleaseSemaphore(&s->LayerInfo.Lock);
            free_ = TRUE;
        }
        UnlockIBase(lock);
    }
    if (!free_)
        return 'm';
    if (!held_waiting && handle) {
        if (!start_helper(&held_waiting, held_main, "amigentd probe", (APTR)handle))
            return 0;
        wait_flag(&held_waiting, PROBE_MS);
    }
    return held_waiting ? 'h' : 0;
}

/* Runs of equal pixels as u8 count-1, r, g, b, crossing row ends. Returns the
   packed length, or 0 once it would reach len, the raw size. */
static ULONG pack_rgb(const UBYTE *p, ULONG len, UBYTE *out)
{
    const UBYTE *end = p + len;
    ULONG n = 0;

    while (p < end) {
        const UBYTE *q = p + 3;
        while (q < end && q - p < 256 * 3 && q[0] == p[0] && q[1] == p[1] && q[2] == p[2])
            q += 3;
        if (n + 4 >= len)
            return 0;
        out[n] = (q - p) / 3 - 1;
        out[n + 1] = p[0];
        out[n + 2] = p[1];
        out[n + 3] = p[2];
        n += 4;
        p = q;
    }
    return n;
}

/* The screen FRAME_RGB reads: a handle from SCREENS, set by SCREEN_FRONT with
 * arg 1; 0 for the front one. Ends with the connection. A screen that has
 * closed meanwhile gives the front one. */
static ULONG aim;

static BOOL frame_rgb(BOOL packed, LONG x, LONG y, LONG w, LONG h)
{
    struct Screen *scr;
    ULONG lock, len, n = 0;
    UBYTE head[8], *buf = NULL, *runs = NULL;
    BOOL ok;

    lock = LockIBase(0);
    for (scr = IntuitionBase->FirstScreen; aim && scr && (ULONG)scr != aim; scr = scr->NextScreen)
        ;
    if (!scr)
        scr = IntuitionBase->FirstScreen;
    if (!w || x + w > scr->Width) w = scr->Width - x;
    if (!h || y + h > scr->Height) h = scr->Height - y;
    if (w <= 0 || h <= 0 || w * h > RGB_MAX || !(buf = AllocVec(w * h * 3, MEMF_ANY)))
        w = h = 0;
    else
        read_rgb(scr, x, y, w, h, buf);
    UnlockIBase(lock);
    len = w * h * 3;
    if (packed && len && (runs = AllocVec(len, MEMF_ANY)))
        n = pack_rgb(buf, len, runs);
    be16(head, w);
    be16(head + 2, h);
    if (!packed)
        ok = put(head, 4) && put(buf, len);
    else if (n) {
        be32(head + 4, n);
        ok = put(head, 8) && put(runs, n);
    } else {
        be32(head + 4, len);
        ok = put(head, 8) && put(buf, len);
    }
    ok = ok && flush();
    FreeVec(runs);
    FreeVec(buf);
    return ok;
}

/* Gadget box on the screen, from the window's place and the relative flags. */
static void gadget_box(struct Window *w, struct Gadget *g, LONG *box)
{
    LONG x = g->LeftEdge, y = g->TopEdge, gw = g->Width, gh = g->Height;

    if (g->Flags & GFLG_RELRIGHT) x += w->Width - 1;
    if (g->Flags & GFLG_RELBOTTOM) y += w->Height - 1;
    if (g->Flags & GFLG_RELWIDTH) gw += w->Width;
    if (g->Flags & GFLG_RELHEIGHT) gh += w->Height;
    if ((w->Flags & WFLG_GIMMEZEROZERO) && !(g->GadgetType & GTYP_GZZGADGET)) {
        x += w->BorderLeft;
        y += w->BorderTop;
    }
    box[0] = w->LeftEdge + x;
    box[1] = w->TopEdge + y;
    box[2] = gw;
    box[3] = gh;
}

static void t_box(struct text *t, LONG *box)
{
    LONG i;

    for (i = 0; i < 4; i++) {
        t_tab(t);
        t_num(t, box[i]);
    }
}

static void t_itext(struct text *t, struct IntuiText *it)
{
    BOOL first = TRUE;

    for (; it; it = it->NextText) {
        if (!it->IText)
            continue;
        if (!first)
            t_chr(t, ' ');
        t_str(t, it->IText, TRUE);
        first = FALSE;
    }
}

/* GadTools buttons carry their label as an itexticlass image; its data is the text. */
static struct IntuiText *image_text(struct Image *im)
{
    struct IClass *cl;

    if (!im || im->Depth != CUSTOMIMAGEDEPTH)
        return NULL;
    cl = OCLASS(im);
    if (!cl || !cl->cl_ID || strcmp((const char *)cl->cl_ID, "itexticlass"))
        return NULL;
    return (struct IntuiText *)im->ImageData;
}

/* want: a screen handle from SCREENS, or 0 for the front screen; a handle that
 * isn't in the list any more gives the front screen (the S line tells which).
 * windows_only: no gadgets, and after each title the task its messages go to
 * (from 1.7.0), only as an address: the port may be going away. sys_only, with
 * it (from 1.8.0): each window's size limits after that, and the G lines of its
 * system gadgets, enough for a remote desktop to drag windows itself. */
static BOOL ui_tree(ULONG want, BOOL screen_only, BOOL windows_only, BOOL sys_only)
{
    static const char *const sys[] = {"", "size", "drag", "sdrag", "depth", "sdepth",
                                      "zoom", "", "close"};
    struct text t = {0};
    struct Screen *s;
    struct Layer *l;
    ULONG lock;
    char hold = held();

    lock = LockIBase(0);
    for (s = IntuitionBase->FirstScreen; want && s && (ULONG)s != want; s = s->NextScreen)
        ;
    if (!s)
        s = IntuitionBase->FirstScreen;
    t_chr(&t, 'S');
    t_tab(&t);
    t_hex(&t, (ULONG)s);
    t_tab(&t);
    t_num(&t, s->Width);
    t_tab(&t);
    t_num(&t, s->Height);
    t_tab(&t);
    t_str(&t, screen_title(s), FALSE);
    t_tab(&t);  /* from 1.3.0: m menu open, h new windows held back */
    if (hold)
        t_chr(&t, hold);
    t_tab(&t);  /* from 1.3.0: where Intuition has the pointer on this screen */
    t_num(&t, s->MouseX);
    t_tab(&t);
    t_num(&t, s->MouseY);
    t_chr(&t, '\n');
    /* Layers run front to back; the window list does not. */
    for (l = screen_only ? NULL : s->LayerInfo.top_layer; l; l = l->back) {
        struct Window *w;
        struct Gadget *g;
        LONG box[4], n = 0;

        for (w = s->FirstWindow; w && w != (struct Window *)l->Window; w = w->NextWindow)
            ;
        if (!w)
            continue;
        box[0] = w->LeftEdge, box[1] = w->TopEdge, box[2] = w->Width, box[3] = w->Height;
        t_chr(&t, 'W');
        t_tab(&t);
        t_hex(&t, (ULONG)w);
        t_box(&t, box);
        t_tab(&t);
        if (w == IntuitionBase->ActiveWindow) t_chr(&t, 'a');
        if (w->Flags & WFLG_BACKDROP) t_chr(&t, 'b');
        t_tab(&t);
        t_str(&t, w->Title, FALSE);
        if (windows_only) {
            struct MsgPort *port = w->UserPort;

            t_tab(&t);
            t_hex(&t, port && (port->mp_Flags & PF_ACTION) == PA_SIGNAL ? (ULONG)port->mp_SigTask : 0);
            if (sys_only) {
                box[0] = w->MinWidth, box[1] = w->MinHeight, box[2] = w->MaxWidth, box[3] = w->MaxHeight;
                t_box(&t, box);
            }
        }
        t_chr(&t, '\n');
        for (g = windows_only && !sys_only ? NULL : w->FirstGadget; g; g = g->NextGadget, n++) {
            UWORD type = g->GadgetType;
            if (sys_only && !(type & GTYP_SYSGADGET))
                continue;
            gadget_box(w, g, box);
            t_chr(&t, 'G');
            t_tab(&t);
            t_hex(&t, (ULONG)w);
            t_tab(&t);
            t_num(&t, n);
            t_box(&t, box);
            t_tab(&t);
            if (type & GTYP_SYSGADGET)
                t_str(&t, (const UBYTE *)"sys", FALSE);
            else switch (type & GTYP_GTYPEMASK) {
            case GTYP_BOOLGADGET:
                t_str(&t, (const UBYTE *)(g->Activation & GACT_TOGGLESELECT ? "check" : "button"), FALSE);
                break;
            case GTYP_PROPGADGET: t_str(&t, (const UBYTE *)"prop", FALSE); break;
            case GTYP_STRGADGET: t_str(&t, (const UBYTE *)"string", FALSE); break;
            default: t_str(&t, (const UBYTE *)"other", FALSE); break;
            }
            t_tab(&t);
            if (g->Flags & GFLG_DISABLED) t_chr(&t, 'd');
            if (g->Flags & GFLG_SELECTED) t_chr(&t, 's');
            t_tab(&t);
            if (type & GTYP_SYSGADGET)
                t_str(&t, (const UBYTE *)sys[(type & GTYP_SYSTYPEMASK) >> 4 <= 8 ?
                                             (type & GTYP_SYSTYPEMASK) >> 4 : 0], FALSE);
            else if ((g->Flags & GFLG_LABELMASK) == GFLG_LABELSTRING)
                t_str(&t, (const UBYTE *)g->GadgetText, TRUE);
            else if ((g->Flags & GFLG_LABELMASK) == GFLG_LABELITEXT)
                t_itext(&t, g->GadgetText);
            else
                t_itext(&t, image_text((struct Image *)g->GadgetText));
            t_chr(&t, '\n');
        }
    }
    UnlockIBase(lock);
    return send_text(&t);
}

/* WINDOW_BOX: the window at this address, on any screen, moved by dx, dy
 * (size FALSE) or made that much wider and taller (TRUE): what a drag of its
 * drag bar or size gadget does, in one step and without a picture on the way.
 * By how much, not where to: the PC's picture of the window may be a moment
 * old, the drag the person made is not. Kept on the screen and within the
 * window's limits, as Intuition keeps a drag. 1 when the window has gone. */
static BOOL window_box(ULONG handle, BOOL size, LONG dx, LONG dy)
{
    struct Screen *s;
    struct Window *w = NULL;
    ULONG lock;
    LONG a, b, lo, hi;

    lock = LockIBase(0);
    for (s = IntuitionBase->FirstScreen; s && !w; s = s->NextScreen)
        for (w = s->FirstWindow; w && (ULONG)w != handle; w = w->NextWindow)
            ;
    if (w && !size) {
        a = w->LeftEdge + dx, b = w->TopEdge + dy;
        hi = w->WScreen->Width - w->Width, a = a > hi ? hi : a, a = a < 0 ? 0 : a;
        hi = w->WScreen->Height - w->Height, b = b > hi ? hi : b, b = b < 0 ? 0 : b;
        dx = a - w->LeftEdge, dy = b - w->TopEdge;
    } else if (w) {
        a = w->Width + dx, b = w->Height + dy;
        hi = w->WScreen->Width - w->LeftEdge;
        if (w->MaxWidth && (LONG)(UWORD)w->MaxWidth < hi) hi = (UWORD)w->MaxWidth;
        lo = w->MinWidth;
        a = a > hi ? hi : a, a = a < lo ? lo : a;
        hi = w->WScreen->Height - w->TopEdge;
        if (w->MaxHeight && (LONG)(UWORD)w->MaxHeight < hi) hi = (UWORD)w->MaxHeight;
        lo = w->MinHeight;
        b = b > hi ? hi : b, b = b < lo ? lo : b;
        dx = a - w->Width, dy = b - w->Height;
    }
    UnlockIBase(lock);
    if (!w)
        return reply(1);
    /* Intuition must not be called under LockIBase; it carries the change out
     * itself, between two input events, so a window that closes meanwhile is
     * the same risk as a click on it. */
    if (dx || dy) {
        if (size)
            SizeWindow(w, dx, dy);
        else
            MoveWindow(w, dx, dy);
    }
    return reply(0);
}

static void t_item(struct text *t, struct MenuItem *it, LONG *box)
{
    t_box(t, box);
    t_tab(t);
    if (it->Flags & ITEMENABLED) t_chr(t, 'e');
    if ((it->Flags & CHECKIT) && (it->Flags & CHECKED)) t_chr(t, 'c');
    t_tab(t);
    if ((it->Flags & COMMSEQ) && it->Command)
        t_chr(t, it->Command);
    t_tab(t);
    if ((it->Flags & ITEMTEXT) && it->ItemFill)
        t_itext(t, (struct IntuiText *)it->ItemFill);
    else
        t_str(t, (const UBYTE *)"(image)", FALSE);
    t_chr(t, '\n');
}

/* Boxes as Intuition places them: titles in the screen bar, items below their title,
 * sub items next to their item. Menu patches that draw elsewhere are not seen. */
static BOOL menus(void)
{
    struct text t = {0};
    struct Window *w;
    struct Menu *m;
    ULONG lock;
    LONG mi = 0;

    lock = LockIBase(0);
    w = IntuitionBase->ActiveWindow;
    if (w) {
        /* RMBTRAP: the right button goes to the program, the strip never shows. */
        t_chr(&t, 'A');
        t_tab(&t);
        t_hex(&t, (ULONG)w);
        t_tab(&t);
        if (w->Flags & WFLG_RMBTRAP) t_chr(&t, 'r');
        t_tab(&t);
        t_str(&t, w->Title, FALSE);
        t_chr(&t, '\n');
    }
    for (m = w ? w->MenuStrip : NULL; m; m = m->NextMenu, mi++) {
        struct Screen *s = w->WScreen;
        struct MenuItem *it;
        LONG box[4], ii = 0, bar = s->BarHeight + 1;

        box[0] = m->LeftEdge, box[1] = 0, box[2] = m->Width, box[3] = bar;
        t_chr(&t, 'M');
        t_tab(&t);
        t_num(&t, mi);
        t_box(&t, box);
        t_tab(&t);
        if (m->Flags & MENUENABLED) t_chr(&t, 'e');
        t_tab(&t);
        t_str(&t, (const UBYTE *)m->MenuName, FALSE);
        t_chr(&t, '\n');
        for (it = m->FirstItem; it; it = it->NextItem, ii++) {
            struct MenuItem *sub;
            LONG ix = m->LeftEdge + it->LeftEdge + MENU_X, iy = bar + it->TopEdge + MENU_Y, si = 0;

            box[0] = ix, box[1] = iy, box[2] = it->Width, box[3] = it->Height;
            t_chr(&t, 'I');
            t_tab(&t);
            t_num(&t, mi);
            t_tab(&t);
            t_num(&t, ii);
            t_item(&t, it, box);
            for (sub = it->SubItem; sub; sub = sub->NextItem, si++) {
                box[0] = ix + sub->LeftEdge + SUB_X, box[1] = iy + sub->TopEdge + SUB_Y;
                box[2] = sub->Width, box[3] = sub->Height;
                t_chr(&t, 'U');
                t_tab(&t);
                t_num(&t, mi);
                t_tab(&t);
                t_num(&t, ii);
                t_tab(&t);
                t_num(&t, si);
                t_item(&t, sub, box);
            }
        }
    }
    UnlockIBase(lock);
    return send_text(&t);
}

/* ---- setup ------------------------------------------------------------ */

static BOOL put_file(UWORD path_len, ULONG size)
{
    UBYTE *buf = AllocVec(CHUNK, MEMF_ANY);
    char *path = AllocVec(path_len + 1, MEMF_ANY);
    BPTR fh = 0;
    BOOL alive = FALSE, ok = FALSE;

    if (!buf || !path) {
        FreeVec(buf);
        FreeVec(path);
        return skip(path_len) && skip(size) && reply(1);
    }
    if (!receive(path, path_len))
        goto done;
    path[path_len] = 0;
    if (setup_mode)
        fh = Open(path, MODE_NEWFILE);
    ok = fh != 0;
    while (size > 0) {
        ULONG n = size > CHUNK ? CHUNK : size;
        if (!receive(buf, n))
            goto done;
        if (ok && Write(fh, buf, n) != n)
            ok = FALSE;
        size -= n;
    }
    alive = TRUE;
done:
    if (fh) {
        Close(fh);
        if (!ok || !alive)
            DeleteFile(path);
    }
    FreeVec(buf);
    FreeVec(path);
    return alive && reply(ok ? 0 : 1);
}

static BOOL run_command(UWORD len)
{
    char *line = AllocVec(len + 1, MEMF_ANY);
    BPTR in, nil;
    LONG rc = 255;

    if (!line)
        return skip(len) && reply(255);
    if (!receive(line, len)) {
        FreeVec(line);
        return FALSE;
    }
    line[len] = 0;
    if (setup_mode) {
        in = Open("NIL:", MODE_OLDFILE);
        nil = Open("NIL:", MODE_NEWFILE);
        if (in && nil) {
            rc = SystemTags(line, SYS_Input, in, SYS_Output, nil,
                            NP_StackSize, 65536, NP_Priority, 0, NP_WindowPtr, -1, TAG_END);
            if (rc < 0 || rc > 255)
                rc = 255;
        }
        if (in) Close(in);
        if (nil) Close(nil);
    }
    FreeVec(line);
    return reply(rc);
}

/* ---- connections ------------------------------------------------------ */

static void drop_client(void)
{
    if (client >= 0) {
        mon_say('S', "screen link closed", NULL);
        /* Reset rather than close: whatever still sits in the send buffer would
         * otherwise hold up the next client on a slow link. */
        struct linger now = {1, 0};
        setsockopt(client, SOL_SOCKET, SO_LINGER, &now, sizeof(now));
        CloseSocket(client);
        client = -1;
    }
    out_len = 0;
    in_have = nacks = 0;
    aim = 0;
    set_buttons(0);
    keys_let_go();
    if (hw_down)
        hw_buttons(0);
    ObtainSemaphore(&picture);
    if (want)
        memset(want, 0, cols * rows);
    wanted = 0;
    ReleaseSemaphore(&picture);
}

/* Nobody looks at the screen any more: both pictures and the frame packer go
 * back to free memory, so an idle amigentd costs a small Amiga next to
 * nothing. The next frame starts from scratch, as after a new screen size,
 * and CLIENT answers 1. The reader only touches the classic picture, under
 * the semaphore, and with nothing wanted it doesn't fit a new one. */
static void free_pictures(void)
{
    ObtainSemaphore(&picture);
    free_frame();
    if (zz.fails < ZZ_GIVE_UP)  /* after a timeout the card may still write to its buffers */
        zz_free();  /* the ZZ9000 mirror too; the next look starts the card over */
    zz.reset = TRUE;
    zz.cur = NULL;  /* a new cur may get the old address */
    ReleaseSemaphore(&picture);
    free_planar();
    z_free(frame_z);
    frame_z = NULL;
    owner = powner = 0;
    cconn = pconn = 0;
}

/* The screen client went away of itself (closed, broke off or fell silent).
 * serve() may already be holding a newcomer that asked for the screen, and
 * the failure of its first command is one way this is reached. Freeing here
 * would drop the picture that newcomer still uses. With nobody waiting,
 * free_pictures() releases both pictures and, unless the ZZ9000 has been
 * given up, its mirror. */
static void lose_client(void)
{
    LONG i;

    drop_client();
    for (i = 0; i < PENDING; i++)
        if (pend[i].fd >= 0 && pend[i].screen)
            return;
    free_pictures();
}

/* First line of the key file, at most KEY_MAX bytes, trailing blanks cut. Read for
 * every connection, so a key put there during SETUP counts from the next one on. */
static void load_key(void)
{
    ULONG words[KEY_MAX / 4];  /* even address for the 68000 */
    UBYTE *buf = (UBYTE *)words;
    BPTR fh = Open(secret_file, MODE_OLDFILE);
    LONG n = 0, i;

    secret_len = 0;
    if (!fh)
        return;
    n = Read(fh, buf, KEY_MAX);
    Close(fh);
    if (n <= 0)
        return;
    for (i = 0; i < n && buf[i] != '\n' && buf[i] != '\r'; i++)
        ;
    while (i > 0 && (buf[i - 1] == ' ' || buf[i - 1] == '\t'))
        i--;
    memset(secret, 0, sizeof(secret));
    memcpy(secret, buf, i);
    secret_len = i;
}

/* A failed attempt costs a second for everyone: one guess per second at most. */
static BOOL refuse(void)
{
    reply(1);
    Delay(50);
    return FALSE;
}

static BOOL key_matches(const UBYTE *got, UWORD len)
{
    UBYTE diff = len != secret_len;
    LONG i;

    for (i = 0; i < KEY_MAX; i++)  /* the same work whatever matches */
        diff |= got[i] ^ secret[i];
    return secret_len ? !diff : !trial[0];
}

static BOOL auth(UWORD len)
{
    UBYTE got[KEY_MAX];

    memset(got, 0, sizeof(got));
    if (!receive(got, len < KEY_MAX ? len : KEY_MAX) || (len > KEY_MAX && !skip(len - KEY_MAX)))
        return FALSE;
    if (!key_matches(got, len)) {
        mon_say('E', "refused a wrong key", NULL);
        return refuse();
    }
    authed = TRUE;
    mon_say('S', "screen link up", NULL);
    return reply(0);
}

/* ---- links: small blocking transfers on any socket, from any process ---- */

struct zpack;

struct link {
    struct Library *base;  /* each process has its own bsdsocket.library */
    LONG fd;
    struct zpack *zp;  /* after COMPRESS: bulk replies go out packed */
};

static BOOL z_send(struct link *l, const UBYTE *data, ULONG len);
static BOOL z_send_file(struct link *l, BPTR fh, ULONG size, UBYTE *buf);

/* secs 0 waits for ever. A Ctrl-C ends the wait and stays set for the caller. */
static BOOL l_wait(struct link *l, BOOL writing, LONG secs)
{
    struct Library *SocketBase = l->base;
    struct timeval tv;
    ULONG sigs = SIGBREAKF_CTRL_C;
    fd_set s;

    tv.tv_sec = secs;
    tv.tv_usec = 0;
    FD_ZERO(&s);
    FD_SET(l->fd, &s);
    if (WaitSelect(l->fd + 1, writing ? NULL : &s, writing ? &s : NULL, NULL,
                   secs ? &tv : NULL, &sigs) > 0)
        return TRUE;
    if (sigs & SIGBREAKF_CTRL_C)
        SetSignal(SIGBREAKF_CTRL_C, SIGBREAKF_CTRL_C);
    return FALSE;
}

static BOOL l_send(struct link *l, const void *data, ULONG len, LONG secs)
{
    struct Library *SocketBase = l->base;
    const UBYTE *p = data;
    LONG n;

    while (len > 0) {
        if (!l_wait(l, TRUE, secs))
            return FALSE;
        n = send(l->fd, (UBYTE *)p, len, 0);
        if (n < 0 && Errno() == EWOULDBLOCK)
            continue;
        if (n <= 0)
            return FALSE;
        p += n;
        len -= n;
        net_out += n;
    }
    return TRUE;
}

static BOOL l_recv(struct link *l, void *data, ULONG len, LONG secs)
{
    struct Library *SocketBase = l->base;
    UBYTE *p = data;
    LONG n;

    while (len > 0) {
        if (!l_wait(l, FALSE, secs))
            return FALSE;
        n = recv(l->fd, p, len, 0);
        if (n < 0 && Errno() == EWOULDBLOCK)
            continue;
        if (n <= 0)
            return FALSE;
        p += n;
        len -= n;
        net_in += n;
    }
    return TRUE;
}

static BOOL l_skip(struct link *l, ULONG len, LONG secs)
{
    UBYTE scratch[512];

    while (len > 0) {
        ULONG n = len > sizeof(scratch) ? sizeof(scratch) : len;
        if (!l_recv(l, scratch, n, secs))
            return FALSE;
        len -= n;
    }
    return TRUE;
}

/* Waits as l_wait does, IO_SECONDS at most for the next bytes, and never past
 * deadline_ms: a sender that stops is dropped, one that trickles ends too. */
static BOOL l_wait_until(struct link *l, BOOL writing, ULONG deadline_ms)
{
    struct Library *SocketBase = l->base;
    struct timeval tv;
    ULONG sigs = SIGBREAKF_CTRL_C;
    fd_set s;
    LONG left;

    left = (LONG)(deadline_ms - now_ms());
    if (left <= 0)
        return FALSE;
    if (left > IO_SECONDS * 1000L)
        left = IO_SECONDS * 1000L;
    tv.tv_sec = left / 1000;
    tv.tv_usec = (left % 1000) * 1000;
    FD_ZERO(&s);
    FD_SET(l->fd, &s);
    if (WaitSelect(l->fd + 1, writing ? NULL : &s, writing ? &s : NULL, NULL, &tv, &sigs) > 0)
        return TRUE;
    if (sigs & SIGBREAKF_CTRL_C)
        SetSignal(SIGBREAKF_CTRL_C, SIGBREAKF_CTRL_C);
    return FALSE;
}

static BOOL l_recv_until(struct link *l, void *data, ULONG len, ULONG deadline_ms)
{
    struct Library *SocketBase = l->base;
    UBYTE *p = data;
    LONG n;

    while (len > 0) {
        if (!l_wait_until(l, FALSE, deadline_ms))
            return FALSE;
        n = recv(l->fd, p, len, 0);
        if (n < 0 && Errno() == EWOULDBLOCK)
            continue;
        if (n <= 0)
            return FALSE;
        p += n;
        len -= n;
        net_in += n;
    }
    return TRUE;
}

static BOOL l_skip_until(struct link *l, ULONG len, ULONG deadline_ms)
{
    UBYTE scratch[512];

    while (len > 0) {
        ULONG n = len > sizeof(scratch) ? sizeof(scratch) : len;
        if (!l_recv_until(l, scratch, n, deadline_ms))
            return FALSE;
        len -= n;
    }
    return TRUE;
}

/* ---- newcomers --------------------------------------------------------- */

/* A connection only becomes the screen client with its first screen command, so
 * one that sends its key or asks for a command channel leaves the screen alone. */

static void close_fd(LONG fd)
{
    struct linger now = {1, 0};

    setsockopt(fd, SOL_SOCKET, SO_LINGER, &now, sizeof(now));
    CloseSocket(fd);
}

static void close_pending(LONG i)
{
    close_fd(pend[i].fd);
    pend[i].fd = -1;
}

static void accept_pending(void)
{
    struct sockaddr_in addr;
    LONG len = sizeof(addr), fd, one = 1, low = SEND_STEP, buffer = SEND_BUFFER, i, old = 0;
    BOOL locked;
    UBYTE hello[8] = {'A', 'M', 'G', 'T', 0, PROTOCOL_VERSION, 0, 0};
    struct link l;

    fd = accept(listener, (struct sockaddr *)&addr, AMIGENT_SOCKLEN(&len));
    if (fd < 0)
        return;
    for (i = 0; i < PENDING && pend[i].fd >= 0; i++)
        if (pend[i].since < pend[old].since)
            old = i;
    if (i == PENDING) {  /* no room: the one waiting longest goes */
        close_pending(old);
        i = old;
    }
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    IoctlSocket(fd, FIONBIO, (char *)&one);  /* waits go through WaitSelect */
    setsockopt(fd, SOL_SOCKET, SO_SNDLOWAT, &low, sizeof(low));
    setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &buffer, sizeof(buffer));
    load_key();
    /* Operational TLSONLY closes remote plaintext whether or not the TLS
     * port is listening. SETUP is only the operator's SETUP argument. */
    if (trial[0] && !secret_len) {
        close_fd(fd);
        return;
    }
    locked = tls_only && !setup_mode;
    hello[7] = (secret_len ? 1 : 0) | (tls_ready ? 2 : 0) | (locked ? 4 : 0) | (trial[0] ? 8 : 0);
    l.base = SocketBase;
    l.fd = fd;
    /* Strangers get the hello, so they know where the door is, then out.
     * 127.0.0.1 is our own TLS pumps, and whoever sits at the Amiga. */
    if (!l_send(&l, hello, 8, HELLO_SECONDS) ||
        (locked && addr.sin_addr.s_addr != htonl(INADDR_LOOPBACK)) ||
        (trial[0] && !l_send(&l, trial, 32, HELLO_SECONDS))) {
        close_fd(fd);
        return;
    }
    pend[i].fd = fd;
    pend[i].addr = addr.sin_addr.s_addr;
    pend[i].have = 0;
    pend[i].authed = secret_len == 0;
    pend[i].screen = FALSE;
    pend[i].since = now_ms();
}

static void start_channel(LONG i);

/* The newcomer has sent something: a key, a channel request, or a screen command. */
static void step(LONG i)
{
    struct newcomer *p = &pend[i];
    struct link l;
    LONG n;

    l.base = SocketBase;
    l.fd = p->fd;
    n = recv(p->fd, p->cmd + p->have, sizeof(p->cmd) - p->have, 0);
    if (n < 0 && Errno() == EWOULDBLOCK)
        return;
    if (n <= 0) {
        close_pending(i);
        return;
    }
    if ((p->have += n) < sizeof(p->cmd))
        return;
    if (p->cmd[0] == CMD_AUTH) {
        UWORD len = p->cmd[2] << 8 | p->cmd[3];
        UBYTE got[KEY_MAX];

        memset(got, 0, sizeof(got));
        if (!l_recv(&l, got, len < KEY_MAX ? len : KEY_MAX, HELLO_SECONDS) ||
            (len > KEY_MAX && !l_skip(&l, len - KEY_MAX, HELLO_SECONDS))) {
            close_pending(i);
            return;
        }
        p->have = 0;
        if (key_matches(got, len)) {
            p->authed = TRUE;
            if (!l_send(&l, "\0", 1, HELLO_SECONDS))
                close_pending(i);
            return;
        }
    } else if (p->authed) {
        if (p->cmd[0] == CMD_CHANNEL)
            start_channel(i);
        else if (trial[0])
            close_pending(i);
        else
            p->screen = TRUE;  /* serve() hands it the screen */
        return;
    }
    mon_say('E', "refused a newcomer: wrong key", NULL);
    l_send(&l, "\1", 1, HELLO_SECONDS);
    Delay(50);  /* as refuse() */
    close_pending(i);
}

/* Adds the listener and the newcomers to r; drops those silent for too long. */
/* ---- finding the Amiga ---------------------------------------------------- */

/* SHA-256 (FIPS 180-4) and HMAC (RFC 2104), for one thing only: an Amiga that
 * moved (DHCP) answers a PC that knows its key, and nobody else. The PC sends
 * "AMGT?", version 1, 16 random bytes and the first 16 bytes of the HMAC of
 * those 22 under the key, to the broadcast address or each address of its
 * network, UDP, on amigentd's port. amigentd answers only when that checks out,
 * so a stranger learns nothing, not even that an Amiga is there, and the key
 * never travels. The answer carries the same 16 bytes and its own HMAC, so the
 * PC knows it is this Amiga and the answer is fresh. A block costs a 7 MHz
 * 68000 a few milliseconds; the key's two pads are hashed once. */
static const ULONG sha_k[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};

struct sha {
    ULONG h[8], len;  /* len: bytes so far */
    UBYTE buf[64];
};

#define SHA_ROR(x, n) ((x) >> (n) | (x) << (32 - (n)))

static void sha_block(ULONG *h, const UBYTE *p)
{
    ULONG w[64], a, b, c, d, e, f, g, k, t1, t2;
    LONG i;

    for (i = 0; i < 16; i++, p += 4)
        w[i] = (ULONG)p[0] << 24 | (ULONG)p[1] << 16 | (ULONG)p[2] << 8 | p[3];
    for (; i < 64; i++) {
        a = w[i - 15], b = w[i - 2];
        w[i] = w[i - 16] + (SHA_ROR(a, 7) ^ SHA_ROR(a, 18) ^ a >> 3) + w[i - 7] +
               (SHA_ROR(b, 17) ^ SHA_ROR(b, 19) ^ b >> 10);
    }
    a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], k = h[7];
    for (i = 0; i < 64; i++) {
        t1 = k + (SHA_ROR(e, 6) ^ SHA_ROR(e, 11) ^ SHA_ROR(e, 25)) + ((e & f) ^ (~e & g)) + sha_k[i] + w[i];
        t2 = (SHA_ROR(a, 2) ^ SHA_ROR(a, 13) ^ SHA_ROR(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
        k = g, g = f, f = e, e = d + t1, d = c, c = b, b = a, a = t1 + t2;
    }
    h[0] += a, h[1] += b, h[2] += c, h[3] += d, h[4] += e, h[5] += f, h[6] += g, h[7] += k;
}

static void sha_init(struct sha *s)
{
    static const ULONG iv[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                                0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    memcpy(s->h, iv, sizeof(iv));
    s->len = 0;
}

static void sha_add(struct sha *s, const UBYTE *p, ULONG n)
{
    while (n--) {
        s->buf[s->len++ & 63] = *p++;
        if (!(s->len & 63))
            sha_block(s->h, s->buf);
    }
}

static void sha_end(struct sha *s, UBYTE *out)
{
    ULONG bits = s->len << 3, at = s->len & 63;
    LONG i;

    s->buf[at++] = 0x80;
    if (at > 56) {
        memset(s->buf + at, 0, 64 - at);
        sha_block(s->h, s->buf);
        at = 0;
    }
    memset(s->buf + at, 0, 60 - at);
    s->buf[60] = (UBYTE)(bits >> 24), s->buf[61] = (UBYTE)(bits >> 16);
    s->buf[62] = (UBYTE)(bits >> 8), s->buf[63] = (UBYTE)bits;
    sha_block(s->h, s->buf);
    for (i = 0; i < 8; i++)
        out[4 * i] = (UBYTE)(s->h[i] >> 24), out[4 * i + 1] = (UBYTE)(s->h[i] >> 16),
        out[4 * i + 2] = (UBYTE)(s->h[i] >> 8), out[4 * i + 3] = (UBYTE)s->h[i];
}

/* HMAC-SHA-256 of msg under a key of up to 64 bytes (KEY_MAX). pads: the two
 * hash states after the key's inner and outer pad, made by hmac_pads(). */
static void hmac_pads(const UBYTE *key, LONG klen, struct sha *pads)
{
    UBYTE pad[64];
    LONG i, j;

    for (j = 0; j < 2; j++) {
        for (i = 0; i < 64; i++)
            pad[i] = (UBYTE)((i < klen ? key[i] : 0) ^ (j ? 0x5c : 0x36));
        sha_init(&pads[j]);
        sha_add(&pads[j], pad, 64);
    }
}

static void hmac(const struct sha *pads, const UBYTE *msg, ULONG n, UBYTE *out)
{
    struct sha s = pads[0];
    UBYTE inner[32];

    sha_add(&s, msg, n);
    sha_end(&s, inner);
    s = pads[1];
    sha_add(&s, inner, 32);
    sha_end(&s, out);
}

#define FIND_ASK "AMGT?\1"
#define FIND_ANSWER "AMGT!\1"
#define FIND_TAG 16    /* bytes of the HMAC that go on the wire */
#define FIND_RATE 16   /* questions checked a second at most: a flood costs nothing much */

static void finder_open(UWORD port)
{
    struct sockaddr_in addr;
    LONG one = 1;

    if ((finder = socket(AF_INET, SOCK_DGRAM, 0)) < 0)
        return;
    memset(&addr, 0, sizeof(addr));
    addr.sin_len = sizeof(addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(finder, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        CloseSocket(finder);
        finder = -1;
        return;
    }
    IoctlSocket(finder, FIONBIO, (char *)&one);
}

/* One question off the UDP port, answered if it knows our key. */
static void finder_answer(void)
{
    static struct sha pads[2];
    static LONG pads_for = -1;  /* secret_len the pads were made with */
    static ULONG second, count;
    struct sockaddr_in from;
    LONG len = sizeof(from), n, k;
    UBYTE in[64], out[128], mac[32], diff = 0, *o;
    ULONG lock, now = now_ms() / 1000;
    char name[33];

    n = recvfrom(finder, in, sizeof(in), 0, (struct sockaddr *)&from, AMIGENT_SOCKLEN(&len));
    if (n != 6 + 16 + FIND_TAG || memcmp(in, FIND_ASK, 6) || !secret_len)
        return;
    if (now != second)
        second = now, count = 0;
    if (++count > FIND_RATE)
        return;
    if (pads_for != secret_len) {  /* the key is read once; a new one comes with a restart */
        hmac_pads(secret, secret_len, pads);
        pads_for = secret_len;
    }
    hmac(pads, in, 6 + 16, mac);
    for (k = 0; k < FIND_TAG; k++)  /* the same work whatever matches */
        diff |= mac[k] ^ in[6 + 16 + k];
    if (diff)
        return;
    memcpy(out, FIND_ANSWER, 6);
    memcpy(out + 6, in + 6, 16);
    o = out + 22;
    be16(o, plain_port), o += 2;
    be16(o, tls_open ? plain_port + 1 : 0), o += 2;
    *o++ = PROTOCOL_VERSION;
    *o++ = tls_only ? 1 : 0;
    lock = LockIBase(0);
    be16(o, IntuitionBase->FirstScreen->Width), be16(o + 2, IntuitionBase->FirstScreen->Height);
    UnlockIBase(lock);
    o += 4;
    if (gethostname(name, sizeof(name) - 1) != 0)
        name[0] = 0;
    name[sizeof(name) - 1] = 0;
    *o = (UBYTE)strlen(name);
    memcpy(o + 1, name, *o);
    o += 1 + *o;
    k = strlen(version + 15);  /* "1.8.0 (date)": the number up to the blank */
    for (n = 0; n < k && version[15 + n] != ' '; n++)
        ;
    *o = (UBYTE)n;
    memcpy(o + 1, version + 15, n);
    o += 1 + n;
    hmac(pads, out, o - out, mac);
    memcpy(o, mac, FIND_TAG);
    o += FIND_TAG;
    sendto(finder, out, o - out, 0, (struct sockaddr *)&from, sizeof(from));
}

static LONG watch(fd_set *r, LONG top)
{
    LONG i;

    FD_SET(listener, r);
    if (listener > top)
        top = listener;
    if (finder >= 0) {
        FD_SET(finder, r);
        if (finder > top)
            top = finder;
    }
    for (i = 0; i < PENDING; i++) {
        if (pend[i].fd < 0 || pend[i].screen)
            continue;
        if (now_ms() - pend[i].since > IDLE_SECONDS * 1000) {
            close_pending(i);
            continue;
        }
        FD_SET(pend[i].fd, r);
        if (pend[i].fd > top)
            top = pend[i].fd;
    }
    return top;
}

/* Serves what watch() found ready. TRUE if a newcomer wants the screen. */
static BOOL newcomers(fd_set *r)
{
    LONG i;
    BOOL wants = FALSE;

    for (i = 0; i < PENDING; i++)
        if (pend[i].fd >= 0 && !pend[i].screen && FD_ISSET(pend[i].fd, r))
            step(i);
    if (FD_ISSET(listener, r))
        accept_pending();
    if (finder >= 0 && FD_ISSET(finder, r))
        finder_answer();
    for (i = 0; i < PENDING; i++)
        if (pend[i].fd >= 0 && pend[i].screen)
            wants = TRUE;
    return wants;
}

/* ---- command channels -------------------------------------------------- */

static BOOL c_hung(struct link *l);

/* Every reply starts with a status: 0, or an error with u16 length and text. */
static BOOL c_ok(struct link *l)
{
    return l_send(l, "\0", 1, IO_SECONDS);
}

static BOOL c_fail(struct link *l, UBYTE status, const char *text)
{
    UBYTE head[3];
    UWORD n = strlen(text);

    mon_say('E', "failed:", text);

    head[0] = status;
    be16(head + 1, n);
    return l_send(l, head, 3, IO_SECONDS) && l_send(l, text, n, IO_SECONDS);
}

/* The AmigaDOS text for an error code. */
static BOOL c_fault(struct link *l, LONG code)
{
    ULONG words[25];  /* even address for the 68000 */
    char *buf = (char *)words;
    LONG n, i;
    char num[12];

    if (!code)
        return c_fail(l, 1, "failed");
    if (code == ERROR_HUNG)
        return c_hung(l);
    /* The text is in the Amiga's language; " [code]" lets the PC tell which it was. */
    Fault(code, NULL, buf, sizeof(words) - 14);
    for (n = code, i = 0; n > 0 && i < 10; n /= 10)
        num[i++] = '0' + (char)(n % 10);
    for (n = 0; buf[n]; n++)
        ;
    buf[n++] = ' ';
    buf[n++] = '[';
    while (i > 0)
        buf[n++] = num[--i];
    buf[n++] = ']';
    buf[n] = 0;
    return c_fail(l, 1, buf);
}

static BOOL c_text(struct link *l, struct text *t)
{
    UBYTE head[5];
    BOOL ok;

    if (t->broke) {
        FreeVec(t->buf);
        return c_fault(l, ERROR_NO_FREE_STORE);
    }
    head[0] = 0;
    be32(head + 1, t->len);
    ok = l_send(l, head, 5, IO_SECONDS) &&
         (l->zp ? z_send(l, t->buf, t->len) : l_send(l, t->buf, t->len, IO_SECONDS));
    FreeVec(t->buf);
    return ok;
}

/* A name of len bytes from the request. NULL with *alive still set: no memory. */
/* ---- monitor: a line per request for amigent-monitor's window ---------- */

/* amigent-monitor opens this public port; each line goes there as a message
 * the monitor frees (no reply). Nobody listening costs one FindPort. */
#define MON_PORT "Amigent.monitor"
#define MON_TEXT 160

struct monmsg {
    struct Message m;
    UBYTE kind;  /* A agent, C command, I input, T typed, V screen, S link, E error */
    UBYTE pad;
    char text[2];
};

/* The monitor's task, so waiting for a text skips its window (its log would
 * match what amiga_wait_text looks for) and TEXT marks it. Refreshed by every
 * mon_say, the statistics among them once a second. */
static struct Task *volatile mon_task;
static volatile ULONG mon_quiet_until;  /* now_ms(): the monitor gets nothing before, see QUIET */

static void mon_say(UBYTE kind, const char *what, const char *arg)
{
    struct MsgPort *port;
    struct monmsg *m;
    LONG a = strlen(what), b = arg ? strlen(arg) : 0, i;

    if (kind == 'C')
        flight_note(what, arg);  /* the flight recorder's "last request" */
    if (kind != 'Q' && mon_quiet_until && (LONG)(mon_quiet_until - now_ms()) > 0)
        return;  /* a measurement runs: its window must not draw meanwhile */

    Forbid();
    port = FindPort(MON_PORT);
    mon_task = port ? port->mp_SigTask : NULL;
    Permit();
    if (!port)
        return;
    if (a + b > MON_TEXT)
        b = a > MON_TEXT ? 0 : MON_TEXT - a;
    if (!(m = AllocVec(sizeof(*m) + a + b + 1, MEMF_PUBLIC | MEMF_CLEAR)))
        return;
    m->m.mn_Node.ln_Type = NT_MESSAGE;
    m->m.mn_Length = sizeof(*m) + a + b + 1;
    m->kind = kind;
    memcpy(m->text, what, a);
    if (b) {
        m->text[a] = ' ';
        memcpy(m->text + a + 1, arg, b);
    }
    for (i = 0; m->text[i]; i++)
        if ((UBYTE)m->text[i] < 32 || (UBYTE)m->text[i] == 127)
            m->text[i] = ' ';
    Forbid();
    if ((port = FindPort(MON_PORT)))
        PutMsg(port, &m->m);
    Permit();
    if (!port)
        FreeVec(m);
}

/* x,y as text into out (at least 16 bytes). */
static void mon_xy(char *out, LONG x, LONG y)
{
    char *p = out;
    LONG v, i, d;

    for (i = 0; i < 2; i++) {
        v = i ? y : x;
        if (v < 0) {
            *p++ = '-';
            v = -v;
        }
        for (d = 10000; d > 1 && v < d; d /= 10)
            ;
        for (; d; d /= 10)
            *p++ = '0' + v / d % 10;
        if (!i)
            *p++ = ',';
    }
    *p = 0;
}

static void dec(char *p, ULONG v);

/* Once a second: bytes in and out so far, command links open, screen link
 * up; the monitor turns that into rates and keeps no log line for it. */
static void mon_stats(void)
{
    static ULONG last;
    struct channel *c;
    char buf[64];
    LONG n = 0;
    ULONG now = now_ms();

    if (now - last < 1000)
        return;
    last = now;
    for (c = chans; c < chans + CHANNEL_SLOTS; c++)
        if (c->proc)
            n++;
    dec(buf, net_in);
    strcat(buf, " ");
    dec(buf + strlen(buf), net_out);
    strcat(buf, " ");
    dec(buf + strlen(buf), n);
    strcat(buf, client >= 0 ? " 1" : " 0");
    mon_say('K', buf, NULL);
}

static char *c_name(struct link *l, UWORD len, BOOL *alive)
{
    char *name = AllocVec(len + 1, MEMF_ANY);

    *alive = name ? l_recv(l, name, len, IO_SECONDS) : l_skip(l, len, IO_SECONDS);
    if (name && !*alive) {
        FreeVec(name);
        return NULL;
    }
    if (name)
        name[len] = 0;
    return name;
}

static ULONG next_run(void)
{
    ULONG n;

    Forbid();
    n = ++runs;
    Permit();
    return n;
}

/* Decimal into p, with a 0 at the end. */
static void dec(char *p, ULONG v)
{
    char d[12];
    LONG n = 0;

    do
        d[n++] = '0' + v % 10;
    while (v /= 10);
    while (n)
        *p++ = d[--n];
    *p = 0;
}

static void t_pad(struct text *t, LONG v, LONG digits)
{
    char d[12];
    LONG n;

    dec(d, v);
    for (n = strlen(d); n < digits; n++)
        t_chr(t, '0');
    t_str(t, (const UBYTE *)d, FALSE);
}

/* YYYY-MM-DD HH:MM:SS */
static void t_date(struct text *t, const struct DateStamp *ds)
{
    static const UBYTE month_days[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    LONG days = ds->ds_Days, y = 1978, m = 0, len;
    BOOL leap;

    for (;;) {
        leap = y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);
        if (days < (len = leap ? 366 : 365))
            break;
        days -= len;
        y++;
    }
    while (days >= (len = month_days[m] + (m == 1 && leap))) {
        days -= len;
        m++;
    }
    t_pad(t, y, 4);
    t_chr(t, '-');
    t_pad(t, m + 1, 2);
    t_chr(t, '-');
    t_pad(t, days + 1, 2);
    t_chr(t, ' ');
    t_pad(t, ds->ds_Minute / 60, 2);
    t_chr(t, ':');
    t_pad(t, ds->ds_Minute % 60, 2);
    t_chr(t, ':');
    t_pad(t, ds->ds_Tick / TICKS_PER_SECOND, 2);
}

/* FILE|DIR, name, size, protection, date; one line. */
static void t_entry(struct text *t, struct FileInfoBlock *fib)
{
    BOOL dir = fib->fib_DirEntryType > 0 && fib->fib_DirEntryType != ST_SOFTLINK;

    t_str(t, (const UBYTE *)(dir ? "DIR" : "FILE"), FALSE);
    t_tab(t);
    t_str(t, (const UBYTE *)fib->fib_FileName, FALSE);
    t_tab(t);
    {
        char size[12];
        dec(size, dir ? 0 : (ULONG)fib->fib_Size);  /* unsigned: files past 2 GB */
        t_str(t, (const UBYTE *)size, FALSE);
    }
    t_tab(t);
    t_hex(t, fib->fib_Protection);
    t_tab(t);
    t_date(t, &fib->fib_Date);
    t_chr(t, '\n');
}

/* ---- file work with a time limit (FILEWAIT, 1.7.0) ----------------------- */

/* A file system that stops answering would keep a channel in Lock() or Read()
 * for good, and four such requests would leave no way in. So a channel hands
 * each DOS call of a file command to a helper process of its own and waits at
 * most file_wait seconds. When that runs out, the channel answers "timeout"
 * and goes on; the helper stays with the call. When the call returns at last,
 * whatever the command left open is closed and the helper ends. Buffers and
 * FileInfoBlocks a handler writes into belong to the proxy, never to the
 * command, so nothing the channel frees is written later. The proxy goes when
 * both sides have let go (refs). A volume whose call hangs gets no new helper:
 * later calls on it fail at once until the hung one returns. */

#define D_FIBS 24          /* FileInfoBlocks a command may use at once (TREE's depth) */
#define D_KEEP 32          /* locks and files left open when a call hung */
#define D_HUNG_MAX 8       /* helpers that may hang at once */

enum { D_LOCK = 1, D_UNLOCK, D_OPEN, D_CLOSE, D_READ, D_WRITE, D_SEEK, D_EXAMINE, D_EXNEXT,
       D_EXAMINEFH, D_DELETE, D_RENAME, D_CREATEDIR, D_SETSIZE, D_INFO, D_SETCOMMENT, D_SETPROT };
static const char *const d_names[] = {
    "", "Lock", "UnLock", "Open", "Close", "Read", "Write", "Seek", "Examine", "ExNext",
    "ExamineFH", "DeleteFile", "Rename", "CreateDir", "SetFileSize", "Info", "SetComment",
    "SetProtection"
};

struct dproxy {
    struct dproxy *next;      /* on proxies, under Forbid */
    struct Process *proc;     /* the helper; NULL: calls run in the channel */
    struct Task *chan;
    BYTE sig;                 /* the channel's: the call is back */
    volatile BOOL busy;       /* a call is out */
    BOOL orphan;              /* nobody waits for it any more; under Forbid */
    LONG refs;                /* channel and helper, under Forbid: the last one frees */
    LONG slot;                /* the channel's number */
    UBYTE op, cmd;
    LONG a, b, c, res, err;
    BPTR dir;                 /* the current directory for the call, 0: as it is */
    ULONG since;              /* now_ms() when the call went out */
    char *name, *name2;       /* paths, the proxy's own copies */
    UBYTE *buf;               /* CHUNK bytes for Read and Write */
    struct FileInfoBlock *fib[D_FIBS];
    struct InfoData *info;
    BPTR keep[D_KEEP];        /* left open by the command when the call hung */
    UBYTE keep_file[D_KEEP];  /* 1: a file handle, 0: a lock */
    LONG nkeep;
    char vol[32];             /* the volume of the path, to keep away from a hung one */
    char what[64];            /* the call and its path, for STUCK and the reply */
};

static struct dproxy *proxies;  /* all of them, under Forbid */

static struct channel *d_chan(void)
{
    struct channel *c = FindTask(NULL)->tc_UserData;

    return c >= chans && c < chans + CHANNEL_SLOTS ? c : NULL;
}

static void d_run(struct dproxy *p)
{
    BPTR old = 0;
    LONG r = 0;

    if (p->dir)
        old = CurrentDir(p->dir);
    SetIoErr(0);
    switch (p->op) {
    case D_LOCK: r = (LONG)Lock((STRPTR)p->name, p->a); break;
    case D_UNLOCK: UnLock((BPTR)p->a); r = 1; break;
    case D_OPEN: r = (LONG)Open((STRPTR)p->name, p->a); break;
    case D_CLOSE: r = Close((BPTR)p->a); break;
    case D_READ: r = Read((BPTR)p->a, p->buf, p->b); break;
    case D_WRITE: r = Write((BPTR)p->a, p->buf, p->b); break;
    case D_SEEK: r = Seek((BPTR)p->a, p->b, p->c); break;
    case D_EXAMINE: r = Examine((BPTR)p->a, p->fib[p->b]); break;
    case D_EXNEXT: r = ExNext((BPTR)p->a, p->fib[p->b]); break;
    case D_EXAMINEFH: r = ExamineFH((BPTR)p->a, p->fib[p->b]); break;
    case D_DELETE: r = DeleteFile((STRPTR)p->name); break;
    case D_RENAME: r = Rename((STRPTR)p->name, (STRPTR)p->name2); break;
    case D_CREATEDIR: r = (LONG)CreateDir((STRPTR)p->name); break;
    case D_SETSIZE: r = SetFileSize((BPTR)p->a, p->b, p->c); break;
    case D_INFO: r = Info((BPTR)p->a, p->info); break;
    case D_SETCOMMENT: r = SetComment((STRPTR)p->name, (STRPTR)p->name2); break;
    case D_SETPROT: r = SetProtection((STRPTR)p->name, p->a); break;
    }
    p->err = IoErr();
    p->res = r;
    if (p->dir)
        CurrentDir(old);
}

/* What the command left open, closed by whoever lets go last. */
static void d_free(struct dproxy *p)
{
    LONG i;

    for (i = 0; i < p->nkeep; i++)
        if (p->keep_file[i])
            Close(p->keep[i]);
        else
            UnLock(p->keep[i]);
    for (i = 0; i < D_FIBS; i++)
        if (p->fib[i])
            FreeDosObject(DOS_FIB, p->fib[i]);
    FreeVec(p->info);
    FreeVec(p->buf);
    FreeVec(p->name);
    FreeVec(p->name2);
    FreeVec(p);
}

static void d_drop(struct dproxy *p)
{
    struct dproxy **at;
    BOOL last;

    Forbid();
    last = --p->refs == 0;
    if (last)
        for (at = &proxies; *at; at = &(*at)->next)
            if (*at == p) {
                *at = p->next;
                break;
            }
    Permit();
    if (last)
        d_free(p);
}

static void AMIGENT_SAVEDS d_main(void)
{
    struct dproxy *p;
    BOOL was, done = FALSE;

    Wait(SIGBREAKF_CTRL_F);
    p = FindTask(NULL)->tc_UserData;
    while (!done) {
        Wait(SIGBREAKF_CTRL_E | SIGBREAKF_CTRL_C);
        if (p->busy)
            d_run(p);
        Forbid();
        was = p->busy;
        p->busy = FALSE;
        done = p->orphan;
        if (was && !done)
            Signal(p->chan, 1UL << p->sig);
        Permit();
    }
    /* What the hung call gave back at last is nobody's: let it go. */
    if (p->res && (p->op == D_LOCK || p->op == D_CREATEDIR))
        UnLock((BPTR)p->res);
    else if (p->res && p->op == D_OPEN)
        Close((BPTR)p->res);
    p->res = 0;
    d_drop(p);
    Forbid();
    children--;
    Signal(server, 1UL << chan_gone);
}

static LONG d_hung_count(void)
{
    struct dproxy *p;
    LONG n = 0;

    Forbid();
    for (p = proxies; p; p = p->next)
        if (p->orphan && p->busy)
            n++;
    Permit();
    return n;
}

/* The volume part of a path, "" for a relative one. */
static void d_volume(const char *path, char *out, LONG size)
{
    LONG n;

    for (n = 0; path && path[n] && path[n] != ':' && n < size - 1; n++)
        out[n] = path[n];
    out[path && path[n] == ':' ? n : 0] = 0;
}

static BOOL same_text(const char *a, const char *b)
{
    for (; *a && *b; a++, b++)
        if ((*a | 0x20) != (*b | 0x20))
            return FALSE;
    return *a == *b;
}

static BOOL d_vol_hung(const char *vol)
{
    struct dproxy *p;
    BOOL hung = FALSE;

    if (!vol[0])
        return FALSE;
    Forbid();
    for (p = proxies; p && !hung; p = p->next)
        hung = p->orphan && p->busy && same_text(p->vol, vol);
    Permit();
    return hung;
}

/* The channel's proxy, made on first use; NULL without memory. */
static struct dproxy *d_proxy(struct channel *c)
{
    struct dproxy *p = c->px;

    if (p)
        return p;
    if (!(p = AllocVec(sizeof(*p), MEMF_PUBLIC | MEMF_CLEAR)))
        return NULL;
    p->chan = FindTask(NULL);
    p->slot = c - chans;
    p->refs = 1;
    p->sig = -1;
    if (file_wait && (p->sig = AllocSignal(-1)) >= 0) {
        Forbid();
        children++;
        Permit();
        p->proc = CreateNewProcTags(NP_Entry, (ULONG)d_main, NP_Name, (ULONG)"amigentd file",
                                    NP_StackSize, 8192, NP_Priority, 1, NP_WindowPtr, -1, TAG_END);
        /* one above the channel: a quick call is back before the channel waits */
        if (p->proc) {
            p->refs = 2;
            p->proc->pr_Task.tc_UserData = p;
            Signal(&p->proc->pr_Task, SIGBREAKF_CTRL_F);
        } else {
            Forbid();
            children--;
            Permit();
            FreeSignal(p->sig);
            p->sig = -1;
        }
    }
    Forbid();
    p->next = proxies;
    proxies = p;
    Permit();
    c->px = p;
    return p;
}

/* The command in hand is over: give the per command memory back, and let go
 * of a proxy whose call hung (the next command makes a new one). With quit,
 * the channel ends: the helper goes too. */
static void d_end(struct channel *c, BOOL quit)
{
    struct dproxy *p = c->px;
    LONG i;

    if (!p)
        return;
    if (!p->orphan && !quit) {
        for (i = 0; i < D_FIBS; i++)
            if (p->fib[i]) {
                FreeDosObject(DOS_FIB, p->fib[i]);
                p->fib[i] = NULL;
            }
        FreeVec(p->buf);
        p->buf = NULL;
        FreeVec(p->info);
        p->info = NULL;
        return;
    }
    if (p->sig >= 0)
        FreeSignal(p->sig);
    Forbid();
    p->orphan = TRUE;
    p->chan = NULL;
    if (p->proc && !p->busy)
        Signal(&p->proc->pr_Task, SIGBREAKF_CTRL_C);  /* idle: it ends now */
    Permit();
    c->px = NULL;
    d_drop(p);
}

static void d_what(struct dproxy *p, UBYTE op, const char *path)
{
    LONG n = strlen(d_names[op]), k;

    strcpy(p->what, d_names[op]);
    if (!path)
        path = p->name ? p->name : "";
    p->what[n++] = ' ';
    for (k = 0; path[k] && n < (LONG)sizeof(p->what) - 1; k++)
        p->what[n++] = path[k] == '\t' || (UBYTE)path[k] < ' ' ? ' ' : path[k];
    p->what[n] = 0;
}

/* One DOS call through the proxy; IoErr() tells as after the call itself.
 * ERROR_HUNG: it ran out of time, or an earlier one of this command did. */
static LONG d_call(UBYTE op, LONG a, LONG b, LONG c, BPTR dir, const char *name, const char *name2)
{
    struct channel *ch = d_chan();
    struct dproxy *p;
    ULONG start;
    LONG left, fail = op == D_READ || op == D_WRITE || op == D_SEEK ? -1 : 0;
    char vol[32];

    if (!ch) {  /* not on a channel: as it is */
        struct dproxy tmp;
        memset(&tmp, 0, sizeof(tmp));
        tmp.op = op;
        tmp.a = a;
        tmp.b = b;
        tmp.c = c;
        tmp.dir = dir;
        tmp.name = (char *)name;
        tmp.name2 = (char *)name2;
        d_run(&tmp);
        SetIoErr(tmp.err);
        return tmp.res;
    }
    if (ch->hung) {
        SetIoErr(ERROR_HUNG);
        return fail;
    }
    d_volume(name, vol, sizeof(vol));
    if (file_wait && name && d_vol_hung(vol)) {
        strcpy(ch->hung_what, d_names[op]);
        strcat(ch->hung_what, " on ");
        strcat(ch->hung_what, vol);
        strcat(ch->hung_what, ": (hangs already)");
        ch->hung = TRUE;
        SetIoErr(ERROR_HUNG);
        return fail;
    }
    if (file_wait && d_hung_count() >= D_HUNG_MAX) {
        strcpy(ch->hung_what, "file work: too many calls hang already");
        ch->hung = TRUE;
        SetIoErr(ERROR_HUNG);
        return fail;
    }
    if (!(p = d_proxy(ch))) {
        SetIoErr(ERROR_NO_FREE_STORE);
        return fail;
    }
    if (name || name2) {
        FreeVec(p->name);
        FreeVec(p->name2);
        p->name = p->name2 = NULL;
        if ((name && !(p->name = AllocVec(strlen(name) + 1, MEMF_ANY))) ||
            (name2 && !(p->name2 = AllocVec(strlen(name2) + 1, MEMF_ANY)))) {
            SetIoErr(ERROR_NO_FREE_STORE);
            return fail;
        }
        if (name)
            strcpy(p->name, name);
        if (name2)
            strcpy(p->name2, name2);
        if (name && !dir)  /* a path below a lock stays on the lock's volume */
            strcpy(p->vol, vol);
    }
    p->op = op;
    p->a = a;
    p->b = b;
    p->c = c;
    p->dir = dir;
    p->cmd = ch->cmd;
    p->res = 0;
    p->err = 0;
    d_what(p, op, name);
    p->since = start = now_ms();
    if (!p->proc) {
        d_run(p);
        SetIoErr(p->err);
        return p->res;
    }
    SetSignal(0, 1UL << p->sig);
    p->busy = TRUE;
    Signal(&p->proc->pr_Task, SIGBREAKF_CTRL_E);
    while (p->busy) {
        if ((left = file_wait * 1000L - (LONG)(now_ms() - start)) <= 0)
            break;
        if (wait_ms(left, (1UL << p->sig) | SIGBREAKF_CTRL_C) & SIGBREAKF_CTRL_C)
            break;
    }
    Forbid();
    if (p->busy)
        p->orphan = TRUE;
    Permit();
    if (p->orphan) {
        strcpy(ch->hung_what, p->what);
        ch->hung = TRUE;
        SetIoErr(ERROR_HUNG);
        return fail;
    }
    SetIoErr(p->err);
    return p->res;
}

/* A lock or file the command is done with: closed through the proxy, or left
 * to the helper of a call that hangs. */
static void d_let_go(BPTR h, BOOL file)
{
    struct channel *ch = d_chan();
    struct dproxy *p = ch ? ch->px : NULL;

    if (!h)
        return;
    if (ch && ch->hung) {
        if (p && p->orphan) {
            Forbid();
            if (p->nkeep < D_KEEP) {
                p->keep[p->nkeep] = h;
                p->keep_file[p->nkeep++] = file;
            }
            Permit();
        }
        if (!p || p->orphan)
            return;  /* no proxy left to hold it: it stays open rather than wait */
        ch->hung = FALSE;  /* its own proxy is well: close it there */
        d_call(file ? D_CLOSE : D_UNLOCK, (LONG)h, 0, 0, 0, NULL, NULL);
        ch->hung = TRUE;
        return;
    }
    d_call(file ? D_CLOSE : D_UNLOCK, (LONG)h, 0, 0, 0, NULL, NULL);
}

static BPTR d_lock(const char *path, LONG mode, BPTR dir)
{
    return (BPTR)d_call(D_LOCK, mode, 0, 0, dir, path, NULL);
}

static BPTR d_open(const char *path, LONG mode, BPTR dir)
{
    return (BPTR)d_call(D_OPEN, mode, 0, 0, dir, path, NULL);
}

static void d_unlock(BPTR lock)
{
    d_let_go(lock, FALSE);
}

static BOOL d_close(BPTR fh)
{
    struct channel *ch = d_chan();

    if (!fh)
        return TRUE;
    if (ch && ch->hung) {
        d_let_go(fh, TRUE);
        return FALSE;
    }
    return d_call(D_CLOSE, (LONG)fh, 0, 0, 0, NULL, NULL) != 0;
}

/* The proxy's buffer: CHUNK bytes, for the command in hand. */
static UBYTE *d_buf(void)
{
    struct channel *ch = d_chan();
    struct dproxy *p = ch ? d_proxy(ch) : NULL;

    if (p && !p->buf)
        p->buf = AllocVec(CHUNK, MEMF_ANY);
    return p ? p->buf : NULL;
}

/* FileInfoBlock i of the proxy, for Examine and ExNext. */
static struct FileInfoBlock *d_fib(LONG i)
{
    struct channel *ch = d_chan();
    struct dproxy *p = ch ? d_proxy(ch) : NULL;

    if (p && !p->fib[i])
        p->fib[i] = AllocDosObject(DOS_FIB, NULL);
    return p ? p->fib[i] : NULL;
}

/* Read into buf (the caller's or the proxy's own), at most CHUNK bytes. */
static LONG d_read(BPTR fh, void *buf, LONG n)
{
    UBYTE *mine;
    LONG got;

    if (!d_chan())
        return Read(fh, buf, n);
    if (!(mine = d_buf())) {
        SetIoErr(ERROR_NO_FREE_STORE);
        return -1;
    }
    got = d_call(D_READ, (LONG)fh, n > CHUNK ? CHUNK : n, 0, 0, NULL, NULL);
    if (got > 0 && buf != mine) {
        LONG e = IoErr();
        CopyMem(mine, buf, got);
        SetIoErr(e);
    }
    return got;
}

static LONG d_write(BPTR fh, const void *buf, LONG n)
{
    UBYTE *mine;
    LONG done = 0, k, r;

    if (!d_chan())
        return Write(fh, (APTR)buf, n);
    if (!(mine = d_buf())) {
        SetIoErr(ERROR_NO_FREE_STORE);
        return -1;
    }
    while (done < n) {
        k = n - done > CHUNK ? CHUNK : n - done;
        if (buf != mine)
            CopyMem((UBYTE *)buf + done, mine, k);
        if ((r = d_call(D_WRITE, (LONG)fh, k, 0, 0, NULL, NULL)) != k)
            return r < 0 ? r : done + r;
        done += k;
    }
    return done;
}

static LONG d_seek(BPTR fh, LONG pos, LONG mode)
{
    return d_call(D_SEEK, (LONG)fh, pos, mode, 0, NULL, NULL);
}

static BOOL d_examine(BPTR lock, LONG fib)
{
    return d_fib(fib) && d_call(D_EXAMINE, (LONG)lock, fib, 0, 0, NULL, NULL);
}

static BOOL d_exnext(BPTR lock, LONG fib)
{
    return d_fib(fib) && d_call(D_EXNEXT, (LONG)lock, fib, 0, 0, NULL, NULL);
}

static BOOL d_examine_fh(BPTR fh, LONG fib)
{
    return d_fib(fib) && d_call(D_EXAMINEFH, (LONG)fh, fib, 0, 0, NULL, NULL);
}

static BOOL d_delete(const char *path)
{
    return d_call(D_DELETE, 0, 0, 0, 0, path, NULL) != 0;
}

static BOOL d_rename(const char *from, const char *to)
{
    return d_call(D_RENAME, 0, 0, 0, 0, from, to) != 0;
}

static BPTR d_createdir(const char *path)
{
    return (BPTR)d_call(D_CREATEDIR, 0, 0, 0, 0, path, NULL);
}

static LONG d_setsize(BPTR fh, LONG pos, LONG mode)
{
    return d_call(D_SETSIZE, (LONG)fh, pos, mode, 0, NULL, NULL);
}

static BOOL d_setcomment(const char *path, const char *comment)
{
    return d_call(D_SETCOMMENT, 0, 0, 0, 0, path, comment) != 0;
}

static BOOL d_setprot(const char *path, LONG bits)
{
    return d_call(D_SETPROT, bits, 0, 0, 0, path, NULL) != 0;
}

/* Seek takes a signed displacement even on handlers with unsigned file sizes. */
static BOOL seek_start(BPTR fh, ULONG from)
{
    if (d_seek(fh, 0, OFFSET_BEGINNING) == -1)
        return FALSE;
    while (from) {
        LONG step = from > 0x7fffffffUL ? 0x7fffffffL : (LONG)from;
        if (d_seek(fh, step, OFFSET_CURRENT) == -1)
            return FALSE;
        from -= step;
    }
    return TRUE;
}

/* Info about the volume of a lock, into the proxy's InfoData (NULL: failed). */
static struct InfoData *d_info(BPTR lock)
{
    struct channel *ch = d_chan();
    struct dproxy *p = ch ? d_proxy(ch) : NULL;

    if (!p)
        return NULL;
    if (!p->info && !(p->info = AllocVec(sizeof(*p->info), MEMF_ANY)))
        return NULL;
    return d_call(D_INFO, (LONG)lock, 0, 0, 0, NULL, NULL) ? p->info : NULL;
}

/* After a call hung: let the proxy go and carry on with a fresh one. */
static void d_recover(void)
{
    struct channel *ch = d_chan();

    if (ch && ch->hung) {
        d_end(ch, FALSE);
        ch->hung = FALSE;
    }
}

static BOOL d_hung(void)
{
    struct channel *ch = d_chan();

    return ch && ch->hung;
}

/* The reply for a command whose DOS call hung: status 2. */
static BOOL c_hung(struct link *l)
{
    struct channel *ch = d_chan();
    char text[160];

    strcpy(text, "timeout: ");
    strcat(text, ch ? ch->hung_what : "?");
    strcat(text, " - no answer from the file system in time; it is left to a helper");
    return c_fail(l, 2, text);
}

static BOOL c_dir(struct link *l, UWORD len, BOOL itself)
{
    struct text t = {0};
    struct FileInfoBlock *fib = NULL;  /* the proxy's, see FILEWAIT */
    BPTR lock = 0;
    LONG err = 0;
    BOOL alive;
    char *path = c_name(l, len, &alive);

    if (!alive)
        return FALSE;
    mon_say('C', itself ? "stat" : "list", path);
    if (!path || !(fib = d_fib(0)))
        err = ERROR_NO_FREE_STORE;
    else if (!(lock = d_lock(path, SHARED_LOCK, 0)) || !d_examine(lock, 0))
        err = IoErr();
    else if (itself)
        t_entry(&t, fib);
    else if (fib->fib_DirEntryType <= 0)
        err = ERROR_OBJECT_WRONG_TYPE;
    else {
        while (d_exnext(lock, 0))
            t_entry(&t, fib);
        if (IoErr() != ERROR_NO_MORE_ENTRIES)
            err = IoErr();
    }
    d_unlock(lock);
    FreeVec(path);
    if (err) {
        FreeVec(t.buf);
        return c_fault(l, err);
    }
    return c_text(l, &t);
}

/* from: the first byte to send (arg bit 1, from 1.3.0), for following a log;
 * limit: the most bytes to send (arg bit 2, from 1.9.0, "readrange"). */
static BOOL c_read(struct link *l, UWORD len, ULONG from, ULONG limit)
{
    struct FileInfoBlock *fib = NULL;  /* buf and fib are the proxy's, see FILEWAIT */
    UBYTE *buf = NULL, head[5];
    BPTR fh = 0;
    LONG err = 0, n;
    ULONG size = 0;
    BOOL alive;
    char *path = c_name(l, len, &alive);

    if (alive && path)
        mon_say('C', "read", path);
    if (alive) {
        if (!path || !(fib = d_fib(0)) || !(buf = d_buf()))
            err = ERROR_NO_FREE_STORE;
        else if (!(fh = d_open(path, MODE_OLDFILE, 0)) || !d_examine_fh(fh, 0))
            err = IoErr();
        else {
            size = (ULONG)fib->fib_Size > from ? fib->fib_Size - from : 0;
            if (size > limit)
                size = limit;
            /* Some handlers open a read protected file and only refuse the
             * Read: try one before the size goes out, so that is an error
             * reply and not a dropped link. */
            if (size && !seek_start(fh, from))
                err = IoErr() ? IoErr() : ERROR_SEEK_ERROR;
            else if (size && d_read(fh, buf, size > CHUNK ? CHUNK : size) <= 0)
                err = IoErr() ? IoErr() : ERROR_READ_PROTECTED;
            else if (size && !seek_start(fh, from))
                err = IoErr() ? IoErr() : ERROR_SEEK_ERROR;
            if (d_hung())
                err = ERROR_HUNG;
        }
        if (err)
            alive = c_fault(l, err);
        else {
            head[0] = 0;
            be32(head + 1, size);
            alive = l_send(l, head, 5, IO_SECONDS);
            if (alive && l->zp)
                alive = z_send_file(l, fh, size, buf), size = 0;
            /* The size is out, so a read error can only end the link. */
            while (alive && size > 0) {
                n = d_read(fh, buf, size > CHUNK ? CHUNK : size);
                alive = n > 0 && l_send(l, buf, n, IO_SECONDS);
                size -= n;
            }
        }
    }
    d_close(fh);
    FreeVec(path);
    return alive;
}

static BOOL is_dir(const char *path)
{
    struct FileInfoBlock *fib = d_fib(0);
    BPTR lock = fib ? d_lock(path, SHARED_LOCK, 0) : 0;
    BOOL dir = FALSE;

    if (lock && d_examine(lock, 0))
        dir = fib->fib_DirEntryType > 0;
    d_unlock(lock);
    return dir;
}

static struct zin *zi_new(void);
static void zi_free(struct zin *z);
static BOOL zi_into(struct link *l, ULONG size, BPTR fh, LONG *err);

/* The content of from into the existing file to, in place: for a file that
 * can't be deleted because someone holds a lock on it. Room for the new size
 * is taken first, so a full disk stops it before anything changed.
 * 0: done; 1: failed, to is as it was; 2: failed half way, to is damaged
 * (or may be: a call that hung can still land). */
static LONG copy_over(const char *from, const char *to, UBYTE *buf)
{
    BPTR in = d_open(from, MODE_OLDFILE, 0), out = in ? d_open(to, MODE_READWRITE, 0) : 0;
    LONG n = 0, total = 0, size = -1, old = -1, state = 1;

    if (out && d_seek(in, 0, OFFSET_END) >= 0 && (size = d_seek(in, 0, OFFSET_BEGINNING)) >= 0 &&
        d_seek(out, 0, OFFSET_END) >= 0)
        old = d_seek(out, 0, OFFSET_BEGINNING);
    /* A handler that can't make a file longer this way says something else:
     * then it goes as before, and a full disk shows in the Write. */
    if (old >= 0 && size > old && d_setsize(out, size, OFFSET_BEGINNING) < 0 &&
        IoErr() == ERROR_DISK_FULL) {
        d_setsize(out, old, OFFSET_BEGINNING);
        old = -1;
    }
    if (old >= 0) {
        while ((n = d_read(in, buf, CHUNK)) > 0) {
            state = 2;
            if (d_write(out, buf, n) != n)
                break;
            total += n;
        }
        if (n == 0 && total == size && d_setsize(out, total, OFFSET_BEGINNING) >= 0)
            state = 0;
        else if (state == 1 && size > old && d_setsize(out, old, OFFSET_BEGINNING) < 0)
            state = 2;  /* nothing written, but it stays longer than it was */
    }
    if (out && !d_close(out) && !state)
        state = 2;
    d_close(in);
    return state;
}

/* An error, and the temporary file that keeps the whole new content. */
static BOOL c_fault_kept(struct link *l, LONG code, const char *kept)
{
    char *buf = AllocVec(strlen(kept) + 120, MEMF_ANY);
    BOOL ok;

    if (!buf)
        return c_fault(l, code);
    Fault(code, NULL, buf, 72);
    strcat(buf, "; the new file is kept as ");
    strcat(buf, kept);
    strcat(buf, " [");
    dec(buf + strlen(buf), code);
    strcat(buf, "]");
    ok = c_fail(l, 1, buf);
    FreeVec(buf);
    return ok;
}

/* A call hung while the old file made way for the new one: the reply says
 * where the whole new file is. */
static BOOL c_hung_kept(struct link *l, const char *kept)
{
    struct channel *ch = d_chan();
    char *text = AllocVec(strlen(kept) + 200, MEMF_ANY);
    BOOL ok;

    if (!text)
        return c_hung(l);
    strcpy(text, "timeout: ");
    strcat(text, ch ? ch->hung_what : "?");
    strcat(text, " - no answer from the file system in time; the new file is kept as ");
    strcat(text, kept);
    ok = c_fail(l, 2, text);
    FreeVec(text);
    return ok;
}

static struct SignalSemaphore replacing;  /* WRITE's last step: the old file out, the new one in */

/* A new file is written under a temporary name next to it and renamed at the
 * end, so a broken transfer never leaves half a file. packed: the data are a
 * raw deflate stream of size bytes. */
static BOOL c_write(struct link *l, BOOL append, BOOL packed, UWORD len, ULONG size)
{
    UBYTE *buf = AllocVec(CHUNK, MEMF_ANY);
    char *tmp = NULL, name[24];
    BPTR fh = 0;
    LONG err = 0, n;
    BOOL alive, kept = FALSE;
    char *path = c_name(l, len, &alive);

    if (!alive) {
        FreeVec(buf);
        return FALSE;
    }
    if (path)
        mon_say('C', append ? "append" : "write", path);
    if (!path || !buf || (!append && !(tmp = AllocVec(len + sizeof(name) + 2, MEMF_ANY))))
        err = ERROR_NO_FREE_STORE;
    else if (is_dir(path))
        err = ERROR_OBJECT_WRONG_TYPE;
    else if (d_hung())
        err = ERROR_HUNG;
    else if (append) {
        /* Not at the end, the data would land on the start of the file. */
        if ((fh = d_open(path, MODE_READWRITE, 0)) && d_seek(fh, 0, OFFSET_END) < 0)
            err = IoErr() ? IoErr() : ERROR_SEEK_ERROR;
    } else {
        n = (char *)PathPart(path) - path;
        CopyMem(path, tmp, n);
        tmp[n] = 0;
        strcpy(name, "amigentd-");
        dec(name + strlen(name), next_run());
        strcat(name, ".tmp");
        AddPart(tmp, name, len + sizeof(name) + 2);
        fh = d_open(tmp, MODE_NEWFILE, 0);
    }
    if (!err && !fh)
        err = IoErr();
    if (packed) {
        alive = zi_into(l, size, err ? 0 : fh, &err);
        size = 0;
    }
    while (size > 0) {  /* takes all the data even after an error */
        n = size > CHUNK ? CHUNK : size;
        if (!(alive = l_recv(l, buf, n, IO_SECONDS)))
            break;
        if (fh && !err && d_write(fh, buf, n) != n)
            err = IoErr() ? IoErr() : ERROR_DISK_FULL;
        size -= n;
    }
    if (fh && !d_close(fh) && !err)
        err = IoErr();
    if (fh && tmp) {
        if (alive && !err) {
            LONG gone;

            /* One channel at a time from here: two copies into the same file
             * in use would run into each other and leave a mix of both. */
            ObtainSemaphore(&replacing);
            gone = d_delete(path) ? 0 : IoErr();  /* Rename doesn't replace */
            if (!d_rename(tmp, path)) {
                err = IoErr();
                /* The old file can't go (someone keeps a lock on it), comes
                 * right back (a handler or program that watches it), or went
                 * and the new one can't take its name: write the new content
                 * into it instead, and say why if that fails too. */
                if (gone != ERROR_OBJECT_NOT_FOUND || err == ERROR_OBJECT_EXISTS) {
                    LONG state = copy_over(tmp, path, buf);

                    if (!state) {
                        err = 0;
                        d_delete(tmp);
                    } else if (!gone) {
                        /* The old file is gone already: the temporary one is
                         * the only whole copy, so it stays, under its name. */
                        if (err != ERROR_OBJECT_EXISTS)
                            d_delete(path);  /* what copy_over began */
                        kept = TRUE;
                    } else {
                        if (gone != ERROR_OBJECT_NOT_FOUND)
                            err = gone;
                        kept = state == 2;  /* half of it went in: say where the whole one is */
                    }
                }
            }
            /* A call that hung may land yet: the old file may still go, the
             * new one may or may not take its name. The whole one stays. */
            if (err && d_hung())
                kept = TRUE;
            ReleaseSemaphore(&replacing);
        }
        if ((!alive || err) && !kept)
            d_delete(tmp);
    }
    if (alive && d_hung())
        alive = kept ? c_hung_kept(l, tmp) : c_hung(l);
    else if (alive && err == -1)
        alive = c_fail(l, 1, "bad compressed data");
    else if (alive)
        alive = err ? (kept ? c_fault_kept(l, err, tmp) : c_fault(l, err)) : c_ok(l);
    FreeVec(tmp);
    FreeVec(path);
    FreeVec(buf);
    return alive;
}

/* The zlib CRC-32's table, for files, checksums and disks. */
static ULONG crc_table[256];

static void crc_init(void)
{
    ULONG c;
    LONG i, k;

    if (crc_table[255])
        return;
    for (i = 0; i < 256; i++) {  /* two channels may both get here: same values */
        for (c = i, k = 0; k < 8; k++)
            c = c & 1 ? 0xEDB88320UL ^ (c >> 1) : c >> 1;
        crc_table[i] = c;
    }
}

static BOOL c_checksum(struct link *l, const char *path)
{
    ULONG crc = 0xFFFFFFFF;
    UBYTE *buf = AllocVec(CHUNK, MEMF_ANY), head[5];
    BPTR fh = 0;
    LONG n, i, err = 0;

    crc_init();
    if (!buf)
        err = ERROR_NO_FREE_STORE;
    else if (!(fh = d_open(path, MODE_OLDFILE, 0)))
        err = IoErr();
    else {
        while ((n = d_read(fh, buf, CHUNK)) > 0)
            for (i = 0; i < n; i++)
                crc = crc_table[(crc ^ buf[i]) & 0xFF] ^ (crc >> 8);
        if (n < 0)
            err = IoErr();
        d_close(fh);
    }
    FreeVec(buf);
    if (err)
        return c_fault(l, err);
    head[0] = 0;
    be32(head + 1, ~crc);
    return l_send(l, head, 5, IO_SECONDS);
}

/* DELETE, MAKEDIR and CHECKSUM: one name, then status. */
static BOOL c_path_cmd(struct link *l, UBYTE cmd, UWORD len)
{
    LONG err = 0;
    BPTR lock;
    BOOL alive, ok;
    char *path = c_name(l, len, &alive);

    if (!alive)
        return FALSE;
    if (!path)
        return c_fault(l, ERROR_NO_FREE_STORE);
    mon_say('C', cmd == CMD_CHECKSUM ? "checksum" : cmd == CMD_DELETE ? "delete" : "makedir", path);
    if (cmd == CMD_CHECKSUM) {
        ok = c_checksum(l, path);
        FreeVec(path);
        return ok;
    }
    if (cmd == CMD_DELETE) {
        if (!d_delete(path))
            err = IoErr();
    } else if ((lock = d_createdir(path)))
        d_unlock(lock);
    else
        err = IoErr();
    FreeVec(path);
    return err ? c_fault(l, err) : c_ok(l);
}

static BOOL c_rename(struct link *l, UWORD old_len, UWORD new_len)
{
    LONG err = 0;
    BOOL alive, alive2 = FALSE;
    char *from = c_name(l, old_len, &alive), *to = alive ? c_name(l, new_len, &alive2) : NULL;

    if (alive && alive2) {
        if (from && to) {
            mon_say('C', "rename", from);
            mon_say('C', "    to", to);
        }
        if (!from || !to)
            err = ERROR_NO_FREE_STORE;
        else if (!d_rename(from, to))
            err = IoErr();
    }
    FreeVec(from);
    FreeVec(to);
    if (!alive || !alive2)
        return FALSE;
    return err ? c_fault(l, err) : c_ok(l);
}

/* ---- checked append and verified replacement (1.9.0, after reinauer, #54) -- */

/* A client may lose its reply after any prefix reached disk. Only bytes beyond
 * the end are appended, after the part already there was compared. */
static LONG append_at(const char *path, ULONG offset, UWORD count, UBYTE *data)
{
    struct FileInfoBlock *fib = d_fib(0);
    UBYTE *check = d_buf();
    ULONG skip, checked = 0;
    BPTR fh = 0, lock;
    LONG err = 0, n;

    if (!fib || !check)
        return ERROR_NO_FREE_STORE;
    if (offset > 0xFFFFFFFFUL - count)
        return ERROR_SEEK_ERROR;
    if (!(lock = d_lock(path, SHARED_LOCK, 0))) {
        err = IoErr();
        if (offset || err != ERROR_OBJECT_NOT_FOUND)
            return err;
        err = 0;
    } else
        d_unlock(lock);
    if (!(fh = d_open(path, MODE_READWRITE, 0)) || !d_examine_fh(fh, 0)) {
        err = IoErr();
        goto out;
    }
    if (fib->fib_DirEntryType >= 0) {
        err = ERROR_OBJECT_WRONG_TYPE;
        goto out;
    }
    skip = (ULONG)fib->fib_Size - offset;
    if ((ULONG)fib->fib_Size < offset || skip > count) {
        err = ERROR_SEEK_ERROR;
        goto out;
    }
    if (!seek_start(fh, offset)) {
        err = IoErr() ? IoErr() : ERROR_SEEK_ERROR;
        goto out;
    }
    while (checked < skip) {
        n = skip - checked > CHUNK ? CHUNK : skip - checked;
        if (d_read(fh, check, n) != n || memcmp(check, data + checked, n)) {
            err = ERROR_SEEK_ERROR;
            goto out;
        }
        checked += n;
    }
    if (skip < count && d_write(fh, data + skip, count - skip) != (LONG)(count - skip))
        err = IoErr() ? IoErr() : ERROR_DISK_FULL;
out:
    if (fh && !d_close(fh) && !err)
        err = IoErr() ? IoErr() : ERROR_DISK_FULL;
    return d_hung() ? ERROR_HUNG : err;
}

static BOOL zi_block(struct link *l, UWORD wire, UBYTE *data, UWORD count, LONG *err);

static BOOL c_append_at(struct link *l, UWORD len, ULONG offset, UWORD count, BOOL packed)
{
    BOOL alive;
    char *path = c_name(l, len, &alive);
    UBYTE *data = AllocVec(count ? count : 1, MEMF_ANY);
    LONG err = ERROR_NO_FREE_STORE;

    if (alive && packed) {
        UBYTE header[2];

        alive = l_recv(l, header, 2, IO_SECONDS);
        if (alive)
            alive = zi_block(l, (UWORD)(header[0] << 8 | header[1]), path ? data : NULL, count, &err);
    } else if (alive && count)
        alive = data ? l_recv(l, data, count, IO_SECONDS) : l_skip(l, count, IO_SECONDS);
    if (alive && data && path && (!packed || !err)) {
        mon_say('C', "append", path);
        ObtainSemaphore(&replacing);
        err = append_at(path, offset, count, data);
        ReleaseSemaphore(&replacing);
    }
    FreeVec(data);
    FreeVec(path);
    if (!alive)
        return FALSE;
    if (d_hung())
        return c_hung(l);
    return err ? c_fault(l, err) : c_ok(l);
}

/* The staged file takes the target's place. The old one waits under backup
 * until the new one is visible; a backup left over from before needs a look
 * first. When the target can't be moved (in use) or comes right back (a
 * handler that watches it), the staged content goes into it in place, as
 * WRITE does. */
static LONG publish_file(const char *stage, const char *target, const char *backup, UBYTE *buf,
                         BOOL *damaged)
{
    struct FileInfoBlock *fib = d_fib(0);
    char comment[80];
    LONG err, prot, state;
    BPTR lock;

    if (!fib)
        return ERROR_NO_FREE_STORE;
    if ((lock = d_lock(backup, SHARED_LOCK, 0))) {
        d_unlock(lock);
        return ERROR_OBJECT_EXISTS;
    }
    if ((err = IoErr()) != ERROR_OBJECT_NOT_FOUND)
        return err;
    if (!(lock = d_lock(target, SHARED_LOCK, 0))) {
        err = IoErr();
        if (err == ERROR_OBJECT_NOT_FOUND)
            return d_rename(stage, target) ? 0 : IoErr();
        return err;
    }
    err = d_examine(lock, 0) ? 0 : IoErr();
    d_unlock(lock);
    if (err)
        return err;
    if (fib->fib_DirEntryType >= 0)
        return ERROR_OBJECT_WRONG_TYPE;
    if (fib->fib_Protection & FIBF_DELETE)
        return ERROR_DELETE_PROTECTED;
    if (fib->fib_Protection & FIBF_WRITE)
        return ERROR_WRITE_PROTECTED;
    prot = fib->fib_Protection;
    CopyMem(fib->fib_Comment, comment, sizeof(comment));
    comment[sizeof(comment) - 1] = 0;
    if ((comment[0] && !d_setcomment(stage, comment)) || !d_setprot(stage, prot))
        return IoErr();
    if (!d_rename(target, backup)) {
        err = IoErr();
        if (d_hung())
            return ERROR_HUNG;
        if (!(state = copy_over(stage, target, buf))) {  /* in use: into it in place */
            d_delete(stage);
            return 0;
        }
        *damaged = state == 2;  /* half of it went in: the staged file is the whole one */
        return err;
    }
    if (!d_rename(stage, target)) {
        err = IoErr();
        if (d_rename(backup, target))
            return err;  /* back as it was */
        if (IoErr() == ERROR_OBJECT_EXISTS) {
            /* a watcher brought the target back: the new content goes into it */
            if (!(state = copy_over(stage, target, buf))) {
                d_delete(stage);
                if (!d_delete(backup))
                    mon_say('C', "published; retained backup", backup);
                return 0;
            }
            *damaged = state == 2;
        }
        return err;  /* backup still holds the original */
    }
    if (!d_delete(backup))
        mon_say('C', "published; retained backup", backup);
    return 0;
}

static BOOL c_publish(struct link *l, UWORD old_len, UWORD new_len)
{
    BOOL alive, alive2 = FALSE;
    char *stage = c_name(l, old_len, &alive);
    char *target = alive ? c_name(l, new_len, &alive2) : NULL;
    char *backup = AllocVec(old_len + sizeof(".old"), MEMF_ANY);
    UBYTE *buf = AllocVec(CHUNK, MEMF_ANY);
    LONG err = ERROR_NO_FREE_STORE;
    BOOL damaged = FALSE;

    if (alive && alive2 && stage && target && backup && buf) {
        mon_say('C', "publish", target);
        strcpy(backup, stage);
        strcat(backup, ".old");
        ObtainSemaphore(&replacing);
        err = publish_file(stage, target, backup, buf, &damaged);
        ReleaseSemaphore(&replacing);
    }
    FreeVec(buf);
    FreeVec(backup);
    FreeVec(target);
    if (alive && alive2)
        alive = d_hung() ? c_hung_kept(l, stage)
              : !err ? c_ok(l) : damaged ? c_fault_kept(l, err, stage) : c_fault(l, err);
    else
        alive = FALSE;
    FreeVec(stage);
    return alive;
}

static void t_pair(struct text *t, const char *key, ULONG v)
{
    char d[12];

    dec(d, v);
    t_str(t, (const UBYTE *)key, FALSE);
    t_chr(t, '=');
    t_str(t, (const UBYTE *)d, FALSE);
    t_chr(t, '\n');
}

static void t_version(struct text *t, const char *key, UWORD v, UWORD r)
{
    t_str(t, (const UBYTE *)key, FALSE);
    t_chr(t, '=');
    t_num(t, v);
    t_chr(t, '.');
    t_num(t, r);
    t_chr(t, '\n');
}

/* MEMF_TOTAL came with V39; before, the memory list knows. */
static ULONG mem_total(ULONG kind)
{
    struct MemHeader *mh;
    ULONG n = 0;

    if (SysBase->LibNode.lib_Version >= 39)
        return AvailMem(kind | MEMF_TOTAL);
    Forbid();
    for (mh = (struct MemHeader *)SysBase->MemList.lh_Head; mh->mh_Node.ln_Succ;
         mh = (struct MemHeader *)mh->mh_Node.ln_Succ)
        if (mh->mh_Attributes & kind)
            n += (ULONG)mh->mh_Upper - (ULONG)mh->mh_Lower;
    Permit();
    return n;
}

static ULONG pack_rate[3];
static volatile LONG pack_measured;  /* 1 while a channel measures, 2 done */
static BOOL text_on, debug_on;
static void measure_pack(void);
static void hooks_again(void);

#define TASKS_MAX 1024

struct tasks_now {
    struct Task *at[TASKS_MAX];  /* the caller, then those ready, then those waiting */
    LONG ready, count;           /* at[ready] is the first that waits */
};

/* Every task there is. Call under Forbid, which keeps them alive: that stops
 * other tasks, but an interrupt's Signal() still moves one from TaskWait to
 * TaskReady, under a walk of either. Interrupts are off only to copy pointers. */
static struct tasks_now *tasks_now(void)
{
    struct tasks_now *now = AllocVec(sizeof(*now), MEMF_ANY);
    struct Node *n;

    if (!now)
        return NULL;
    Disable();
    now->count = 0;
    now->at[now->count++] = SysBase->ThisTask;
    for (n = SysBase->TaskReady.lh_Head; n->ln_Succ && now->count < TASKS_MAX; n = n->ln_Succ)
        now->at[now->count++] = (struct Task *)n;
    now->ready = now->count;
    for (n = SysBase->TaskWait.lh_Head; n->ln_Succ && now->count < TASKS_MAX; n = n->ln_Succ)
        now->at[now->count++] = (struct Task *)n;
    Enable();
    return now;
}

/* key=name|name|... copied under Forbid: of every node on the list (public
 * ports), or with NULL of the tasks ready and waiting (the caller is running). */
static void t_names(struct text *t, const char *key, struct List *list)
{
    UBYTE *buf = AllocVec(NAMES_MAX, MEMF_ANY);
    struct tasks_now *now = NULL;
    struct Node *n;
    LONG used = 0, i = 1, k;

    if (!buf)
        return;
    Forbid();
    if (!list)
        now = tasks_now();
    if (list || now)
        for (n = list ? list->lh_Head : NULL; list ? n->ln_Succ != NULL : i < now->count;
             n = list ? n->ln_Succ : n, i++) {
            if (now)
                n = (struct Node *)now->at[i];
            const UBYTE *name = (const UBYTE *)n->ln_Name;
            LONG len = 40;

            if (n->ln_Type == NT_PROCESS && ((struct Process *)n)->pr_CLI) {
                /* a Shell process is "Background CLI": the command it runs says more */
                struct CommandLineInterface *cli = BADDR(((struct Process *)n)->pr_CLI);
                const UBYTE *cmd = ram_ok((ULONG)cli, sizeof(*cli)) && cli->cli_CommandName ?
                                   BADDR(cli->cli_CommandName) : NULL;

                if (cmd && ram_ok((ULONG)cmd, 1) && cmd[0] && ram_ok((ULONG)cmd, cmd[0] + 1)) {
                    len = cmd[0];
                    name = cmd + 1;
                    for (k = len - 1; k >= 0; k--)
                        if (name[k] == ':' || name[k] == '/')
                            break;
                    name += k + 1;
                    len -= k + 1;
                }
            }
            if (!name || !*name || len <= 0)
                continue;
            for (k = 0; k < len && name[k] && k < 40 && used < NAMES_MAX - 2; k++)
                buf[used++] = name[k] == '|' || name[k] < ' ' ? ' ' : name[k];
            if (used >= NAMES_MAX - 2)
                break;
            buf[used++] = '|';
        }
    Permit();
    FreeVec(now);
    t_str(t, (const UBYTE *)key, FALSE);
    if (used)
        t_add(t, buf, used - 1);
    t_chr(t, '\n');
    FreeVec(buf);
}

static char self_path[256];

/* PROGDIR: and the program's name, as a path the Shell can run */
static void find_self(int argc, char **argv)
{
    BPTR dir = GetProgramDir();
    char name[108];
    const char *file = NULL;

    if (argc == 0) {
        struct WBStartup *wb = (struct WBStartup *)argv;
        if (wb && wb->sm_NumArgs > 0)
            file = (const char *)wb->sm_ArgList[0].wa_Name;
    } else if (GetProgramName(name, sizeof(name)))
        file = (const char *)FilePart(name);
    if (!dir || !file || !NameFromLock(dir, self_path, sizeof(self_path)) ||
        !AddPart(self_path, file, sizeof(self_path)))
        self_path[0] = 0;
}

static BOOL c_sysinfo(struct link *l)
{
    struct Library *SocketBase = l->base;
    struct text t = {0};
    LONG i;

    /* Snapshot all four fields before the front screen can change. */
    {
        WORD x, y, width = 0, height;
        struct Screen *front;
        Forbid();
        front = IntuitionBase->FirstScreen;
        if (front) {
            x = front->MouseX;
            y = front->MouseY;
            width = front->Width;
            height = front->Height;
        }
        Permit();
        if (width > 0) {
            t_str(&t, (const UBYTE *)"pointer=", FALSE);
            t_num(&t, x);
            t_tab(&t);
            t_num(&t, y);
            t_tab(&t);
            t_num(&t, width);
            t_tab(&t);
            t_num(&t, height);
            t_chr(&t, '\n');
        }
    }
    t_pair(&t, "chip_free", AvailMem(MEMF_CHIP));
    t_pair(&t, "chip_total", mem_total(MEMF_CHIP));
    t_pair(&t, "chip_largest", AvailMem(MEMF_CHIP | MEMF_LARGEST));
    t_pair(&t, "fast_free", AvailMem(MEMF_FAST));
    t_pair(&t, "fast_total", mem_total(MEMF_FAST));
    t_pair(&t, "fast_largest", AvailMem(MEMF_FAST | MEMF_LARGEST));
    t_pair(&t, "total_free", AvailMem(MEMF_ANY));
    t_pair(&t, "screen_paused", pause_left());  /* seconds left, see PAUSE */
    {
        /* Since the Amiga started, by the E clock, and since amigentd did: after
           a lost connection the client tells a restart from a network fault. */
        struct EClockVal ev;
        ULONG hz = ReadEClock(&ev);

        t_pair(&t, "uptime", hz ? (ULONG)((((unsigned long long)ev.ev_hi << 32) | ev.ev_lo) / hz) : 0);
        t_pair(&t, "daemon_uptime", (now_ms() - start_ms) / 1000);
    }
    if (SysBase->LastAlert[0] != 0xFFFFFFFFUL) {  /* the guru before the last reset */
        t_str(&t, (const UBYTE *)"last_alert=", FALSE);
        t_hex(&t, SysBase->LastAlert[0]);
        t_chr(&t, '\n');
        t_str(&t, (const UBYTE *)"last_alert_where=", FALSE);  /* protocol 6: task or address */
        t_hex(&t, SysBase->LastAlert[1]);
        t_chr(&t, '\n');
    }
    t_version(&t, "exec_version", SysBase->LibNode.lib_Version, SysBase->LibNode.lib_Revision);
    t_version(&t, "kickstart", SysBase->LibNode.lib_Version, SysBase->SoftVer);
    t_version(&t, "bsdsocket", SocketBase->lib_Version, SocketBase->lib_Revision);
    t_version(&t, "graphics", GfxBase->LibNode.lib_Version, GfxBase->LibNode.lib_Revision);
    {
        UWORD f = SysBase->AttnFlags;
#ifdef AMIGENT_APOLLO
        BOOL is_apollo = apollo_os_here();
        t_pair(&t, "cpu", (f & (1L << 10)) ? 68080 :
                          f & AFF_68060 ? 68060 : f & AFF_68040 ? 68040 : f & AFF_68030 ? 68030 :
                          f & AFF_68020 ? 68020 : f & AFF_68010 ? 68010 : 68000);
        t_pair(&t, "attn_flags", f);  /* raw, for bits newer than the NDK, such as a 68080's */
        t_str(&t, (const UBYTE *)"os=", FALSE);
        t_str(&t, (const UBYTE *)(is_apollo ? "ApolloOS" : "AmigaOS"), FALSE);
        t_chr(&t, '\n');
        if (is_apollo || (f & (1L << 10))) {
            UWORD board = apollo_board();

            t_str(&t, (const UBYTE *)"board=", FALSE);
            t_hex(&t, board);
            t_chr(&t, '\n');
            t_str(&t, (const UBYTE *)"board_name=", FALSE);
            t_str(&t, (const UBYTE *)apollo_board_name(board), FALSE);
            t_chr(&t, '\n');
            t_pair(&t, "audio", CMD_AUDIO);  /* opcode 49 on Apollo/68080 hardware */
        }
#else
        t_pair(&t, "cpu", f & AFF_68060 ? 68060 : f & AFF_68040 ? 68040 : f & AFF_68030 ? 68030 :
                          f & AFF_68020 ? 68020 : f & AFF_68010 ? 68010 : 68000);
        t_pair(&t, "attn_flags", f);  /* raw, for bits newer than the NDK, such as a 68080's */
#endif
#ifdef __amigaos4__
        t_str(&t, (const UBYTE *)"arch=ppc", FALSE);  /* a native AmigaOS 4 build, not the 68k one */
        t_chr(&t, '\n');
#endif
    }
    /* From protocol 5: how fast this Amiga packs, in KB/s, so the PC can tell
     * whether packing beats the line; and what amigentd records. */
    Forbid();
    i = pack_measured;
    if (!i)
        pack_measured = 1;
    Permit();
    if (!i) {
        measure_pack();
        pack_measured = 2;
    }
    while (pack_measured != 2)
        Delay(5);
    t_pair(&t, "deflate_fast", pack_rate[0]);
    t_pair(&t, "deflate_best", pack_rate[1]);
    t_pair(&t, "inflate", pack_rate[2]);
    hooks_again();
    t_pair(&t, "text", text_on);
    t_pair(&t, "debug", debug_on);
    t_pair(&t, "note", 1);  /* NOTE is understood */
    t_pair(&t, "publish", 1);  /* 1.9.0: PUBLISH, APPEND_AT, READ arg 2 */
    t_pair(&t, "appendat", 1);
    t_pair(&t, "appendpack", 1);
    t_pair(&t, "readrange", 1);  /* READ arg 2, y is the maximum length */
    t_pair(&t, "readfrom", 1);  /* READ takes a start offset */
    t_pair(&t, "loaded", 1);  /* protocol 6: LOADED, PEEK, TASKS, TASKCTL, TRACE */
#if defined(AMIGENT_APOLLO) || defined(__amigaos4__)
    t_pair(&t, "trace", 0);  /* TRACE set refused on Apollo/68080 until validated, and on OS4 */
#else
    t_pair(&t, "trace", 1);
#endif
    t_pair(&t, "poke", allow_poke);  /* POKE only with ALLOWPOKE */
    t_pair(&t, "disks", allow_disks);  /* DEVICES, RAWREAD, BLOCKSUM understood; 1 with ALLOWDISKS */
    t_pair(&t, "probe", 1);  /* LOCKS, CPU, DRAG, QUIET */
    t_pair(&t, "emu68", emu68_present());  /* EMU68 is understood; 1: Emu68 runs here */
    t_pair(&t, "flight", 1);  /* 1.7.0: FLIGHT and STUCK, a spare channel, file calls with a time limit */
    t_pair(&t, "stuck", 1);
    t_pair(&t, "notice", 1);  /* NOTICE (57) is understood */
    t_pair(&t, "direct", raw_live);  /* 1.9.0: the last look read the card's memory, see "direct" */
    t_pair(&t, "hands", 1);  /* 1.8.0: HANDS (58), turns, status 3 for "not your turn" */
    t_pair(&t, "keep", keep != NULL);  /* 1.8.0: flight and kprintf rings survive a warm restart */
    t_pair(&t, "keep_reused", keep_reused);
#ifdef __amigaos4__
    t_pair(&t, "hwbuttons", 0);  /* no port pins to drive there */
    t_pair(&t, "hwmove", 0);
    t_pair(&t, "view", 0);
#else
    t_pair(&t, "hwbuttons", 1);  /* BUTTON arg bit 8: left and right through the port's pins */
    t_pair(&t, "hwmove", 1);  /* MOVE_REL arg bit 8: the mouse through the port's counters */
    t_pair(&t, "view", 1);  /* the picture is a program's own view while one is shown */
#endif
    t_pair(&t, "presence", presence_ms / 1000);
    t_pair(&t, "handsoff", hands_off);
    t_pair(&t, "filewait", file_wait);
    t_pair(&t, "flight_secs", fl_ring ? flight_secs : 0);
    {
        char what[64];
        ULONG secs;
        LONG n = hung_now(what, sizeof(what), &secs);

        t_pair(&t, "hung", n);  /* file calls and handlers that hang now */
        if (n) {
            t_pair(&t, "hung_secs", secs);
            t_str(&t, (const UBYTE *)"hung_what=", FALSE);
            t_str(&t, (const UBYTE *)what, FALSE);
            t_chr(&t, '\n');
        }
    }
    t_str(&t, (const UBYTE *)"execbase=", FALSE);
    t_hex(&t, (ULONG)SysBase);
    t_chr(&t, '\n');
    if (self_path[0]) {  /* where this amigentd lives, for "amigentd FOLLOW" in jobs */
        t_str(&t, (const UBYTE *)"self=", FALSE);
        t_str(&t, (const UBYTE *)self_path, FALSE);
        t_chr(&t, '\n');
    }
    t_pair(&t, "zz9000", zz.shown);  /* the last look went through a ZZ9000's encoder */
    t_names(&t, "ports=", &SysBase->PortList);  /* for the PC to spot other agents */
    t_names(&t, "tasks=", NULL);
    return c_text(l, &t);
}

/* Blocks times block size, which may pass 4 GB. */
static void t_bytes(struct text *t, ULONG blocks, ULONG size)
{
    unsigned long long v = (unsigned long long)blocks * size;
    char d[24];
    LONG n = 0;

    do
        d[n++] = '0' + (int)(v % 10);
    while (v /= 10);
    while (n)
        t_chr(t, d[--n]);
}

static BOOL c_volumes(struct link *l)
{
    struct text t = {0}, names = {0};
    struct DosList *dl;
    struct InfoData *info;
    const UBYTE *name;
    BPTR lock;
    ULONG at;

    /* Names first: asking a handler while holding the list could hang. */
    dl = LockDosList(LDF_VOLUMES | LDF_READ);
    while ((dl = NextDosEntry(dl, LDF_VOLUMES)))
        if (dl->dol_Task) {  /* mounted */
            name = BADDR(dl->dol_Name);
            t_add(&names, name + 1, name[0]);
            t_add(&names, ":", 2);
        }
    UnLockDosList(LDF_VOLUMES | LDF_READ);
    for (at = 0; !names.broke && at < names.len; at += strlen((char *)names.buf + at) + 1) {
        name = names.buf + at;
        if (!(lock = d_lock((const char *)name, SHARED_LOCK, 0))) {
            d_recover();  /* a volume that hangs is left out; the others still count */
            continue;
        }
        if ((info = d_info(lock))) {
            t_str(&t, name, FALSE);
            t_tab(&t);
            t_bytes(&t, info->id_NumBlocksUsed, info->id_BytesPerBlock);
            t_tab(&t);
            t_bytes(&t, info->id_NumBlocks - info->id_NumBlocksUsed, info->id_BytesPerBlock);
            t_tab(&t);
            t_bytes(&t, info->id_NumBlocks, info->id_BytesPerBlock);
            t_tab(&t);
            t_num(&t, info->id_BytesPerBlock);
            t_tab(&t);
            t_hex(&t, (ULONG)info->id_DiskType);  /* 1.7.0: the file system, e.g. 50465303 for PFS3 */
            t_chr(&t, '\n');
        }
        d_unlock(lock);
        d_recover();
    }
    FreeVec(names.buf);
    return c_text(l, &t);
}

/* EXEC: a runner process calls SystemTags, so the channel can watch the clock
 * and break the command. Whoever finishes last frees the run. */
struct run {
    struct Task *chan;
    BYTE sig;
    volatile BOOL done, orphan;
    LONG rc, err;
    BPTR dir;
    char *line;
    char name[32], out[48];
};

/* Where commands are looked for when no Shell gave us a path, as the
 * Startup-Sequence sets it; C: comes last anyway. */
static const char *const std_path[] = {
    "SYS:Utilities", "SYS:Rexxc", "SYS:System", "S:", "SYS:Prefs", "SYS:WBStartup",
    "SYS:Tools", "SYS:Tools/Commodities", NULL
};

/* A copy of a command path for the command's Shell, which frees it. Without it
 * the command would only find C: programs. It is the path of the Shell that
 * started us; from Workbench, that of the Workbench process, or else std_path.
 * Nodes are a BPTR to the next one and a lock. */
static BPTR copy_path(void)
{
    struct CommandLineInterface *cli = BADDR(((struct Process *)server)->pr_CLI);
    struct Task *wb;
    BPTR first = 0, *link = &first, *from, *node, lock;
    BOOL copied;
    LONG i;

    Forbid();  /* the Workbench process could end meanwhile */
    if (!cli && (wb = FindTask("Workbench")) && wb->tc_Node.ln_Type == NT_PROCESS)
        cli = BADDR(((struct Process *)wb)->pr_CLI);
    for (from = cli ? BADDR(cli->cli_CommandDir) : NULL; from; from = BADDR(from[0])) {
        if (!(node = AllocVec(2 * sizeof(BPTR), MEMF_PUBLIC | MEMF_CLEAR)))
            break;
        node[1] = DupLock(from[1]);
        *link = MKBADDR(node);
        link = &node[0];
    }
    copied = first != 0;
    Permit();
    for (i = 0; !copied && std_path[i]; i++) {  /* also when that path was empty */
        if (!(lock = Lock(std_path[i], SHARED_LOCK)))
            continue;
        if (!(node = AllocVec(2 * sizeof(BPTR), MEMF_PUBLIC | MEMF_CLEAR))) {
            UnLock(lock);
            break;
        }
        node[1] = lock;
        *link = MKBADDR(node);
        link = &node[0];
    }
    return first;
}

static void AMIGENT_SAVEDS runner_main(void)
{
    struct run *r;
    BPTR in, out, old = 0;
    BOOL orphan;

    Wait(SIGBREAKF_CTRL_F);
    r = FindTask(NULL)->tc_UserData;
    if (r->dir)
        old = CurrentDir(r->dir);  /* the shell starts in a copy of it */
    in = Open("NIL:", MODE_OLDFILE);
    out = Open(r->out, MODE_NEWFILE);
    r->rc = -1;
    if (in && out) {
        r->rc = SystemTags(r->line, SYS_Input, in, SYS_Output, out,
                           NP_Error, out, NP_CloseError, FALSE, NP_Name, (ULONG)r->name,
                           NP_Path, copy_path(),
                           NP_StackSize, 65536, NP_Priority, 0, NP_WindowPtr, -1, TAG_END);
        if (r->rc == -1)
            r->err = IoErr();
    } else
        r->err = IoErr();
    if (in) Close(in);
    if (out) Close(out);
    if (r->dir)
        CurrentDir(old);
    Forbid();
    orphan = r->orphan;
    r->done = TRUE;
    if (!orphan)
        Signal(r->chan, 1UL << r->sig);
    Permit();
    if (orphan) {  /* the channel has given up on it */
        DeleteFile(r->out);
        if (r->dir)
            UnLock(r->dir);
        FreeVec(r);
    }
    Forbid();
    children--;
    Signal(server, 1UL << chan_gone);
}

static void free_run(struct run *r)
{
    DeleteFile(r->out);
    if (r->dir)
        UnLock(r->dir);
    FreeVec(r);
}

/* status, i32 return code, u32 length, output */
static BOOL send_output(struct link *l, struct run *r)
{
    UBYTE head[9], *buf = AllocVec(CHUNK, MEMF_ANY);
    BPTR fh = Open(r->out, MODE_OLDFILE);
    LONG n, err = 0;
    ULONG size;
    BOOL alive;

    if (r->rc == -1 && r->err)
        err = r->err;
    else if (!fh)
        err = IoErr();
    else if (!buf)
        err = ERROR_NO_FREE_STORE;
    if (err)
        alive = c_fault(l, err);
    else {
        Seek(fh, 0, OFFSET_END);
        size = Seek(fh, 0, OFFSET_BEGINNING);
        head[0] = 0;
        be32(head + 1, r->rc);
        be32(head + 5, size);
        alive = l_send(l, head, 9, IO_SECONDS);
        if (alive && l->zp)
            alive = z_send_file(l, fh, size, buf), size = 0;
        while (alive && size > 0) {
            n = Read(fh, buf, size > CHUNK ? CHUNK : size);
            alive = n > 0 && l_send(l, buf, n, IO_SECONDS);
            size -= n;
        }
    }
    if (fh)
        Close(fh);
    FreeVec(buf);
    return alive;
}

static BOOL c_exec(struct link *l, UWORD len, UWORD dir_len, UWORD secs)
{
    struct Library *SocketBase = l->base;
    struct run *r = AllocVec(sizeof(*r) + len + dir_len + 2, MEMF_CLEAR);
    struct Process *proc;
    struct Task *shell;
    char *dir;
    ULONG start = now_ms(), n;
    LONG left;
    BOOL quitting = FALSE, alive;

    if (!r)
        return l_skip(l, len + dir_len, IO_SECONDS) && c_fault(l, ERROR_NO_FREE_STORE);
    r->line = (char *)(r + 1);
    dir = r->line + len + 1;
    if (!l_recv(l, r->line, len, IO_SECONDS) || !l_recv(l, dir, dir_len, IO_SECONDS)) {
        FreeVec(r);
        return FALSE;
    }
    r->line[len] = 0;
    dir[dir_len] = 0;
    mon_say('C', "exec", r->line);
    if (dir_len && !(r->dir = d_lock(dir, SHARED_LOCK, 0))) {
        left = IoErr();
        FreeVec(r);
        return c_fault(l, left);
    }
    r->chan = FindTask(NULL);
    n = next_run();
    strcpy(r->name, "amigentd exec ");
    dec(r->name + strlen(r->name), n);
    strcpy(r->out, "T:amigentd-exec-");
    dec(r->out + strlen(r->out), n);
    if ((r->sig = AllocSignal(-1)) < 0) {
        free_run(r);
        return c_fault(l, ERROR_NO_FREE_STORE);
    }
    Forbid();
    children++;
    Permit();
    proc = CreateNewProcTags(NP_Entry, (ULONG)runner_main, NP_Name, (ULONG)"amigentd runner",
                             NP_StackSize, 8192, NP_Priority, 0, NP_WindowPtr, -1, TAG_END);
    if (!proc) {
        Forbid();
        children--;
        Permit();
        FreeSignal(r->sig);
        free_run(r);
        return c_fault(l, ERROR_NO_FREE_STORE);
    }
    proc->pr_Task.tc_UserData = r;
    Signal(&proc->pr_Task, SIGBREAKF_CTRL_F);

    while (!r->done) {
        ULONG sigs;

        if (secs && (left = secs * 1000L - (LONG)(now_ms() - start)) <= 0)
            break;
        sigs = wait_ms(secs ? left : -1, (1UL << r->sig) | SIGBREAKF_CTRL_C);
        if (sigs & SIGBREAKF_CTRL_C) {
            quitting = TRUE;
            break;
        }
    }
    Forbid();
    if (!r->done) {
        r->orphan = TRUE;  /* the runner frees it */
        if ((shell = FindTask(r->name)))
            Signal(shell, SIGBREAKF_CTRL_C);
    }
    Permit();
    FreeSignal(r->sig);
    if (r->orphan)
        return quitting ? FALSE : c_fail(l, 2, "timeout");
    alive = send_output(l, r);
    free_run(r);
    return alive;
}

/* ---- deflate (RFC 1951) ------------------------------------------------- */

/* Packing with the fixed Huffman codes: a block that would not get shorter
 * goes out stored. Level 1 takes the one candidate the hash remembers, level 2
 * walks a chain and looks one byte ahead. Positions count from the start of
 * the context, so a new stream only moves the floor: nothing to clear. */
#define Z_WIN 32768L
#define Z_BUF (2 * Z_WIN)
#define Z_HASH 32768L
#define Z_CHAIN 32
#define Z_NICE 128

struct zpack {
    UBYTE *buf;     /* the last Z_WIN bytes and what is being packed */
    LONG have;      /* bytes in buf */
    ULONG base;     /* position of buf[0] */
    ULONG floor;    /* this stream starts here; nothing before it may match */
    ULONG *head;    /* per hash the last position + 1 */
    ULONG *prev;    /* per position & (Z_WIN - 1) the one before, level 2 */
    ULONG bits;
    LONG nbits, level, stored;  /* stored: blocks in a row that did not pack */
    UBYTE *out;
    LONG olen;
};

static UWORD z_lcode[288];
static UBYTE z_llen[288], z_lsym[259], z_dcode[30];
static const UWORD z_lbase[29] = {3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
                                  35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258};
static const UBYTE z_lextra[29] = {0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
                                   3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0};
static const UWORD z_dbase[30] = {1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
                                  257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145,
                                  8193, 12289, 16385, 24577};
static const UBYTE z_dextra[30] = {0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
                                   7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13};
static BOOL z_ready;

static UWORD z_rev(UWORD code, LONG len)
{
    UWORD r = 0;

    while (len-- > 0) {
        r = r << 1 | (code & 1);
        code >>= 1;
    }
    return r;
}

/* The fixed codes, bit reversed: the stream is filled from the low bit up. */
static void z_tables(void)
{
    LONG i, l;

    Forbid();
    if (!z_ready) {
        for (i = 0; i < 288; i++) {
            if (i < 144) z_lcode[i] = z_rev(0x30 + i, 8), z_llen[i] = 8;
            else if (i < 256) z_lcode[i] = z_rev(0x190 + i - 144, 9), z_llen[i] = 9;
            else if (i < 280) z_lcode[i] = z_rev(i - 256, 7), z_llen[i] = 7;
            else z_lcode[i] = z_rev(0xC0 + i - 280, 8), z_llen[i] = 8;
        }
        for (i = 0; i < 30; i++)
            z_dcode[i] = z_rev(i, 5);
        for (l = 3, i = 0; l <= 258; l++) {
            while (i < 28 && l >= z_lbase[i + 1])
                i++;
            z_lsym[l] = i;
        }
        z_ready = TRUE;
    }
    Permit();
}

static void z_free(struct zpack *z)
{
    if (!z)
        return;
    FreeVec(z->buf);
    FreeVec(z->head);
    FreeVec(z->prev);
    FreeVec(z->out);
    FreeVec(z);
}

/* out holds osize bytes; a block of n bytes needs n + n / 8 + 64. */
static struct zpack *z_new(LONG level, LONG osize)
{
    struct zpack *z = AllocVec(sizeof(*z), MEMF_CLEAR);

    z_tables();
    if (!z)
        return NULL;
    z->level = level;
    z->buf = AllocVec(Z_BUF, MEMF_ANY);
    z->head = AllocVec(Z_HASH * 4, MEMF_CLEAR);
    z->out = AllocVec(osize, MEMF_ANY);
    if (level > 1)
        z->prev = AllocVec(Z_WIN * 4, MEMF_CLEAR);
    if (!z->buf || !z->head || !z->out || (level > 1 && !z->prev)) {
        z_free(z);
        return NULL;
    }
    return z;
}

/* A new stream: what came before is out of reach for matches. */
static void z_start(struct zpack *z)
{
    z->floor = z->base + z->have;
    z->bits = 0;
    z->nbits = 0;
    z->olen = 0;
}

static void z_put(struct zpack *z, ULONG v, LONG n)
{
    z->bits |= v << z->nbits;
    z->nbits += n;
    while (z->nbits >= 8) {
        z->out[z->olen++] = (UBYTE)z->bits;
        z->bits >>= 8;
        z->nbits -= 8;
    }
}

static void z_byte_align(struct zpack *z)
{
    if (z->nbits > 0)
        z_put(z, 0, 8 - z->nbits);
}

#define Z_HASH_OF(p) ((((ULONG)(p)[0] << 10) ^ ((ULONG)(p)[1] << 5) ^ (p)[2]) & (Z_HASH - 1))

static void z_insert(struct zpack *z, LONG i)
{
    ULONG h = Z_HASH_OF(z->buf + i), pos = z->base + i;

    if (z->prev)
        z->prev[pos & (Z_WIN - 1)] = z->head[h];
    z->head[h] = pos + 1;
}

/* The longest match for buf[i] among earlier positions; *dist gets its distance. */
static LONG z_match(struct zpack *z, LONG i, LONG end, LONG *dist)
{
    ULONG pos = z->base + i, cand = z->head[Z_HASH_OF(z->buf + i)];
    ULONG lowest = pos > (ULONG)Z_WIN ? pos - Z_WIN : 0;
    LONG best = 0, chain = z->prev ? Z_CHAIN : 1, max = end - i, n;
    const UBYTE *a = z->buf + i, *b;

    if (lowest < z->floor) lowest = z->floor;
    if (lowest < z->base) lowest = z->base;
    if (max > 258) max = 258;
    while (cand && chain-- > 0) {
        ULONG c = cand - 1;
        if (c < lowest || c >= pos)
            break;
        b = z->buf + (c - z->base);
        if (b[best] == a[best] && b[0] == a[0]) {
            for (n = 0; n < max && a[n] == b[n]; n++)
                ;
            if (n > best) {
                best = n;
                *dist = pos - c;
                if (n >= max || n >= Z_NICE)
                    break;
            }
        }
        if (!z->prev)
            break;
        cand = z->prev[c & (Z_WIN - 1)];
    }
    return best >= 3 ? best : 0;
}

static void z_literal(struct zpack *z, LONG c)
{
    z_put(z, z_lcode[c], z_llen[c]);
}

static void z_copy(struct zpack *z, LONG len, LONG dist)
{
    LONG s = z_lsym[len], d = 0;

    z_put(z, z_lcode[257 + s], z_llen[257 + s]);
    if (z_lextra[s])
        z_put(z, len - z_lbase[s], z_lextra[s]);
    while (d < 29 && dist >= z_dbase[d + 1])
        d++;
    z_put(z, z_dcode[d], 5);
    if (z_dextra[d])
        z_put(z, dist - z_dbase[d], z_dextra[d]);
}

/* n bytes (at most Z_WIN) as one block onto out; last closes the stream. */
static void z_block(struct zpack *z, const UBYTE *data, LONG n, BOOL last)
{
    LONG i, start, end, olen = z->olen, nbits = z->nbits, len, dist, len2, dist2;
    ULONG bits = z->bits;
    BOOL try = z->stored < 2 || (z->stored & 7) == 0;

    if (z->have + n > Z_BUF) {  /* keep the last window, drop the rest */
        LONG keep = z->have > Z_WIN ? Z_WIN : z->have;
        memmove(z->buf, z->buf + z->have - keep, keep);
        z->base += z->have - keep;
        z->have = keep;
    }
    start = z->have;
    if (n)
        CopyMem((APTR)data, z->buf + start, n);
    z->have += n;
    end = start + n;
    if (try) {
        z_put(z, last ? 1 : 0, 1);
        z_put(z, 1, 2);  /* fixed codes */
        for (i = start; i < end;) {
            len = i + 2 < end ? z_match(z, i, end, &dist) : 0;
            if (len && z->level > 1 && len < Z_NICE && i + 3 < end) {
                z_insert(z, i);
                len2 = z_match(z, i + 1, end, &dist2);
                if (len2 > len) {  /* one later is better: a literal first */
                    z_literal(z, z->buf[i]);
                    i++;
                    len = len2, dist = dist2;
                }
            } else if (i + 2 < end)
                z_insert(z, i);
            if (len) {
                LONG k, stop = i + len;
                z_copy(z, len, dist);
                for (k = i + 1; k < stop && k + 2 < end; k++)
                    if (z->level > 1 || len <= 16)
                        z_insert(z, k);
                i = stop;
            } else {
                z_literal(z, z->buf[i]);
                i++;
            }
        }
        z_literal(z, 256);
    }
    /* Stored costs n + 4 bytes plus the header; take it when it is shorter. */
    if (!try || (z->olen - olen) * 8 + z->nbits - nbits > (n + 5) * 8 + 8) {
        z->olen = olen;
        z->bits = bits;
        z->nbits = nbits;
        z->stored++;
        if (!try)
            for (i = start; i + 2 < end; i += 4)  /* keep some of it findable */
                z_insert(z, i);
        z_put(z, last ? 1 : 0, 1);
        z_put(z, 0, 2);
        z_byte_align(z);
        z->out[z->olen++] = (UBYTE)n;
        z->out[z->olen++] = (UBYTE)(n >> 8);
        z->out[z->olen++] = (UBYTE)~n;
        z->out[z->olen++] = (UBYTE)(~n >> 8);
        CopyMem(z->buf + start, z->out + z->olen, n);
        z->olen += n;
    } else
        z->stored = 0;
    if (last)
        z_byte_align(z);
}

static UBYTE *zpack_out(struct zpack *z)
{
    return z->out;
}

static LONG zpack_level(struct zpack *z)
{
    return z->level;
}

/* One whole stream from data into z->out: for a tile. Returns its length. */
static LONG z_pack(struct zpack *z, const UBYTE *data, LONG n)
{
    z_start(z);
    z_block(z, data, n, TRUE);
    return z->olen;
}

/* ---- inflate ------------------------------------------------------------ */

/* Unpacks a raw deflate stream that comes from a socket (or memory, for the
 * speed test) into a file. Decoding goes code length by code length, as the
 * RFC lays out canonical codes. */
struct huff {
    UWORD count[16];
    UWORD symbol[320];
};

struct zin {
    struct link *l;     /* source, or mem */
    const UBYTE *mem;
    ULONG left;         /* compressed bytes still to come */
    UBYTE *ibuf;
    LONG ipos, ilen;
    ULONG bits;
    LONG nbits;
    BOOL bad, dead;     /* bad data; dead link */
    UBYTE *win;         /* 64 KB ring, written out by halves */
    ULONG wpos, flushed, limit;  /* limit: set for bounded APPEND_AT blocks */
    BPTR fh;            /* 0: thrown away */
    LONG err;
    struct huff lit, dist;
};

#define ZIN_BUF 4096

static LONG zi_byte(struct zin *z)
{
    if (z->mem) {
        if (!z->left) {
            z->bad = TRUE;
            return 0;
        }
        z->left--;
        return *z->mem++;
    }
    if (z->ipos == z->ilen) {
        LONG n = z->left > ZIN_BUF ? ZIN_BUF : z->left;
        if (!n || z->dead) {
            z->bad = TRUE;
            return 0;
        }
        if (!l_recv(z->l, z->ibuf, n, IO_SECONDS)) {
            z->dead = z->bad = TRUE;
            return 0;
        }
        z->left -= n;
        z->ipos = 0;
        z->ilen = n;
    }
    return z->ibuf[z->ipos++];
}

static ULONG zi_bits(struct zin *z, LONG n)
{
    ULONG v;

    while (z->nbits < n) {
        z->bits |= (ULONG)zi_byte(z) << z->nbits;
        z->nbits += 8;
    }
    v = z->bits & ((1UL << n) - 1);
    z->bits >>= n;
    z->nbits -= n;
    return v;
}

static void zi_flush(struct zin *z, ULONG upto)
{
    while (z->flushed < upto) {
        ULONG at = z->flushed & 0xFFFF, n = upto - z->flushed;
        if (n > 0x10000 - at)
            n = 0x10000 - at;
        if (z->fh && !z->err && d_write(z->fh, z->win + at, n) != (LONG)n)
            z->err = IoErr() ? IoErr() : ERROR_DISK_FULL;
        z->flushed += n;
    }
}

static void zi_out(struct zin *z, UBYTE c)
{
    if (z->limit && z->wpos >= z->limit) {
        z->bad = TRUE;
        return;
    }
    z->win[z->wpos & 0xFFFF] = c;
    if ((++z->wpos & 0x7FFF) == 0)
        zi_flush(z, z->wpos);
}

/* Canonical code from lengths; FALSE for a set that can't be a code. */
static BOOL zi_build(struct huff *h, const UBYTE *len, LONG n)
{
    UWORD offs[16];
    LONG i, left = 1;

    memset(h->count, 0, sizeof(h->count));
    for (i = 0; i < n; i++)
        h->count[len[i]]++;
    h->count[0] = 0;
    for (i = 1; i < 16; i++) {
        left = (left << 1) - h->count[i];
        if (left < 0)
            return FALSE;
    }
    offs[1] = 0;
    for (i = 1; i < 15; i++)
        offs[i + 1] = offs[i] + h->count[i];
    for (i = 0; i < n; i++)
        if (len[i])
            h->symbol[offs[len[i]]++] = i;
    return TRUE;
}

static LONG zi_decode(struct zin *z, struct huff *h)
{
    LONG code = 0, first = 0, index = 0, len, count;

    for (len = 1; len < 16; len++) {
        code |= zi_bits(z, 1);
        count = h->count[len];
        if (code - first < count)
            return h->symbol[index + code - first];
        index += count;
        first = (first + count) << 1;
        code <<= 1;
        if (z->bad)
            break;
    }
    z->bad = TRUE;
    return 256;
}

static void zi_codes(struct zin *z)
{
    LONG sym, len, dist;

    while (!z->bad) {
        sym = zi_decode(z, &z->lit);
        if (sym < 256)
            zi_out(z, sym);
        else if (sym == 256)
            return;
        else {
            sym -= 257;
            if (sym >= 29) {
                z->bad = TRUE;
                return;
            }
            len = z_lbase[sym] + zi_bits(z, z_lextra[sym]);
            sym = zi_decode(z, &z->dist);
            if (sym >= 30) {
                z->bad = TRUE;
                return;
            }
            dist = z_dbase[sym] + zi_bits(z, z_dextra[sym]);
            if ((ULONG)dist > z->wpos || dist > Z_WIN) {
                z->bad = TRUE;
                return;
            }
            while (len-- > 0)
                zi_out(z, z->win[(z->wpos - dist) & 0xFFFF]);
        }
    }
}

static void zi_fixed(struct zin *z)
{
    UBYTE len[320];
    LONG i;

    for (i = 0; i < 288; i++)
        len[i] = i < 144 ? 8 : i < 256 ? 9 : i < 280 ? 7 : 8;
    zi_build(&z->lit, len, 288);
    for (i = 0; i < 30; i++)
        len[i] = 5;
    zi_build(&z->dist, len, 30);
}

static void zi_dynamic(struct zin *z)
{
    static const UBYTE order[19] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15};
    UBYTE len[320];
    LONG nlen = zi_bits(z, 5) + 257, ndist = zi_bits(z, 5) + 1, ncode = zi_bits(z, 4) + 4, i, sym, rep;

    if (nlen > 286 || ndist > 30) {
        z->bad = TRUE;
        return;
    }
    memset(len, 0, 19);
    for (i = 0; i < ncode; i++)
        len[order[i]] = zi_bits(z, 3);
    if (!zi_build(&z->lit, len, 19)) {
        z->bad = TRUE;
        return;
    }
    for (i = 0; i < nlen + ndist && !z->bad;) {
        sym = zi_decode(z, &z->lit);
        if (sym < 16)
            len[i++] = sym;
        else {
            UBYTE v = 0;
            if (sym == 16) {
                if (!i) {
                    z->bad = TRUE;
                    return;
                }
                v = len[i - 1];
                rep = 3 + zi_bits(z, 2);
            } else if (sym == 17)
                rep = 3 + zi_bits(z, 3);
            else
                rep = 11 + zi_bits(z, 7);
            if (i + rep > nlen + ndist) {
                z->bad = TRUE;
                return;
            }
            while (rep-- > 0)
                len[i++] = v;
        }
    }
    if (z->bad || !zi_build(&z->lit, len, nlen) || !zi_build(&z->dist, len + nlen, ndist))
        z->bad = TRUE;
}

/* The whole stream of size bytes. All of it is taken from the link, also after
 * an error, so the next request lines up. FALSE when the link broke. */
static BOOL zi_run(struct zin *z)
{
    LONG last, type, n;

    do {
        last = zi_bits(z, 1);
        type = zi_bits(z, 2);
        if (type == 0) {  /* stored */
            z->bits = 0;
            z->nbits = 0;
            n = zi_byte(z);
            n |= zi_byte(z) << 8;
            zi_byte(z);
            zi_byte(z);
            while (n-- > 0 && !z->bad)
                zi_out(z, zi_byte(z));
        } else if (type == 1) {
            zi_fixed(z);
            zi_codes(z);
        } else if (type == 2) {
            zi_dynamic(z);
            zi_codes(z);
        } else
            z->bad = TRUE;
    } while (!last && !z->bad);
    zi_flush(z, z->wpos);
    if (!z->mem && !z->dead && z->left)
        z->dead = !l_skip(z->l, z->left, IO_SECONDS);
    return !z->dead;
}

static struct zin *zi_new(void)
{
    struct zin *z = AllocVec(sizeof(*z), MEMF_CLEAR);

    if (z && (!(z->win = AllocVec(0x10000, MEMF_ANY)) || !(z->ibuf = AllocVec(ZIN_BUF, MEMF_ANY)))) {
        FreeVec(z->win);
        FreeVec(z);
        z = NULL;
    }
    return z;
}

static void zi_free(struct zin *z)
{
    if (z) {
        FreeVec(z->win);
        FreeVec(z->ibuf);
        FreeVec(z);
    }
}

/* A checked append fits in the inflate window. Only a complete block goes to
 * append_at, so malformed input never reaches the file. */
static BOOL zi_block(struct link *l, UWORD wire, UBYTE *data, UWORD count, LONG *err)
{
    struct zin *z;
    BOOL alive;

    if (!count || !data || !(z = zi_new())) {
        *err = !count ? ERROR_BAD_NUMBER : ERROR_NO_FREE_STORE;
        return l_skip(l, wire, IO_SECONDS);
    }
    z->l = l;
    z->left = wire;
    z->limit = count;
    alive = zi_run(z);
    *err = z->bad || z->wpos != count ? ERROR_BAD_NUMBER : 0;
    if (alive && !*err)
        CopyMem(z->win, data, count);
    zi_free(z);
    return alive;
}

/* WRITE with packed data: inflate size bytes from the link into fh (0: only
 * take them). *err gets -1 for bad data, or the DOS error. */
static BOOL zi_into(struct link *l, ULONG size, BPTR fh, LONG *err)
{
    struct zin *z = zi_new();
    BOOL alive;

    if (!z) {
        *err = ERROR_NO_FREE_STORE;
        return l_skip(l, size, IO_SECONDS);
    }
    z->l = l;
    z->left = size;
    z->fh = fh;
    alive = zi_run(z);
    if (alive && !*err)
        *err = z->bad ? -1 : z->err;
    zi_free(z);
    return alive;
}

/* ---- how fast this Amiga packs ------------------------------------------ */

/* KB/s for deflate level 1, level 2 and inflate (pack_rate), measured once on
 * text-like data: the PC packs only when that beats the line. */

static ULONG eclock_us(struct EClockVal *a)
{
    struct EClockVal b;
    ULONG hz = ReadEClock(&b);
    unsigned long long t = (((unsigned long long)b.ev_hi << 32) | b.ev_lo) -
                           (((unsigned long long)a->ev_hi << 32) | a->ev_lo);
    return hz ? (ULONG)(t * 1000000ULL / hz) : 0;
}

static void measure_pack(void)
{
    static const char *const words[] = {"Workbench", "  ", "Copy", "ALL", "QUIET", "SYS:", "Libs/",
                                        "\n", "amigent", "1994", "dir", " ", "the", "and", "Disk",
                                        ".info", "0", "12", "LIBS:", "devs", "  ", "\t", "rwed"};
    UBYTE *sample = AllocVec(8192, MEMF_ANY);
    struct zpack *z = NULL;
    struct zin *zi = NULL;
    struct EClockVal start;
    ULONG seed = 12345, us, reps, done, packed = 0;
    /* The thorough level takes 330 KB and a 68000 seconds, and no PC side asks one
     * for it. A third of the fast one's rate stands in: 0 would mean it can't. */
    LONG i, n, level, last = os4_here() || (SysBase->AttnFlags & AFF_68020) ? 2 : 1;

    if (!sample)
        return;
    for (n = 0; n < 8192;) {
        const char *w;
        seed = seed * 1103515245UL + 12345;
        w = words[(seed >> 16) % (sizeof(words) / sizeof(words[0]))];
        for (; *w && n < 8192; w++)
            sample[n++] = *w;
    }
    for (level = 1; level <= last; level++) {
        if (!(z = z_new(level, 8192 + 2048)))
            break;
        reps = 1;
        do {  /* until it took long enough to tell */
            ReadEClock(&start);
            for (i = 0; i < reps; i++)
                z_pack(z, sample, 8192);
            us = eclock_us(&start);
            done = reps;
            reps *= 4;
        } while (us < 50000 && reps < 4096);
        pack_rate[level - 1] = us ? (ULONG)((unsigned long long)done * 8 * 1000000ULL / us) : 999999;
        if (level == last && (zi = zi_new())) {
            packed = z->olen;
            reps = 1;
            do {
                ReadEClock(&start);
                for (i = 0; i < reps; i++) {
                    zi->mem = z->out;
                    zi->left = packed;
                    zi->ipos = zi->ilen = zi->nbits = 0;
                    zi->bits = zi->wpos = zi->flushed = 0;
                    zi->bad = FALSE;
                    zi_run(zi);
                }
                us = eclock_us(&start);
                done = reps;
                reps *= 4;
            } while (us < 50000 && reps < 4096);
            pack_rate[2] = !zi->bad && us ? (ULONG)((unsigned long long)done * 8 * 1000000ULL / us) : 0;
            zi_free(zi);
        }
        z_free(z);
    }
    if (last == 1)
        pack_rate[1] = pack_rate[0] / 3;
    FreeVec(sample);
}

/* ---- packed replies on a command channel --------------------------------- */

/* After COMPRESS, bulk replies come as frames of one deflate stream: u32
 * length and data, ended by a frame of length 0. */
static BOOL z_frame(struct link *l, struct zpack *z, const UBYTE *data, LONG n, BOOL last)
{
    UBYTE head[4];

    z_block(z, data, n, last);
    if (!z->olen)
        return TRUE;
    be32(head, z->olen);
    if (!l_send(l, head, 4, IO_SECONDS) || !l_send(l, z->out, z->olen, IO_SECONDS))
        return FALSE;
    z->olen = 0;
    return last ? l_send(l, "\0\0\0\0", 4, IO_SECONDS) : TRUE;
}

/* A buffer as packed frames. */
static BOOL z_send(struct link *l, const UBYTE *data, ULONG len)
{
    struct zpack *z = l->zp;
    ULONG n;

    z_start(z);
    do {
        n = len > (ULONG)CHUNK ? CHUNK : len;
        if (!z_frame(l, z, data, n, n == len))
            return FALSE;
        data += n;
        len -= n;
    } while (len > 0);
    return TRUE;
}

/* size bytes of an open file as packed frames; FALSE when the link broke. */
static BOOL z_send_file(struct link *l, BPTR fh, ULONG size, UBYTE *buf)
{
    struct zpack *z = l->zp;
    LONG n;

    z_start(z);
    do {
        n = size > (ULONG)CHUNK ? CHUNK : size;
        if (n && d_read(fh, buf, n) != n)
            return FALSE;  /* the size is out already: only a broken link tells */
        if (!z_frame(l, z, buf, n, (ULONG)n == size))
            return FALSE;
        size -= n;
    } while (size > 0);
    return TRUE;
}

/* COMPRESS: 0 off, 1 fast, 2 best. */
static BOOL c_compress(struct link *l, LONG level)
{
    if (l->zp && (level == 0 || l->zp->level != level)) {
        z_free(l->zp);
        l->zp = NULL;
    }
    if (level > 2)
        level = 2;
    if (level && !l->zp && !(l->zp = z_new(level, CHUNK + CHUNK / 8 + 1024)))
        return c_fault(l, ERROR_NO_FREE_STORE);
    return c_ok(l);
}

/* ---- hooks: what programs draw, and their debug output -------------------- */

/* Each patched function gets a stub of its own in front, from src/native/amiga/daemon/hookstub.s:
 * it counts itself busy, calls our hook while one is set, and goes on to the
 * original with all registers as they came. Stubs are never freed, since a task
 * may have just stepped into one when the vector goes back; when a later patch
 * sits on top, the vector can't go back at all and the stub stays in the chain,
 * passing calls through. Either way the next amigentd finds them by name. */
static const UBYTE stub_code[60] = {
    0x48, 0xe7, 0xff, 0xfe, 0x4b, 0xfa, 0x00, 0x26, 0x52, 0xad, 0x00, 0x04, 0x2e, 0x15, 0x67, 0x0c,
    0x28, 0x47, 0x2f, 0x0f, 0x4e, 0x94, 0x58, 0x8f, 0x4b, 0xfa, 0x00, 0x12, 0x53, 0xad, 0x00, 0x04,
    0x4c, 0xdf, 0x7f, 0xff, 0x2f, 0x3a, 0x00, 0x0e, 0x4e, 0x75, 0x4e, 0x71, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0, 0x41, 0x4d, 0x48, 0x54};
#define STUB_HOOK 44
#define STUB_BUSY 48
#define STUB_ORIG 52
#define STUB_SIZE 64

enum { H_TEXT, H_RECTFILL, H_ERASE, H_SETRAST, H_SCROLL, H_SCROLLBF, H_DELLAYER, H_RAWPUT,
       H_CLIPBLIT, H_BLTRP, H_FREEBM, HOOKS };
/* The number goes up with HOOKS: an older amigentd's set has fewer stubs. */
#define HOOKS_NAME "amigent hooks 2"

struct hookset {
    struct SignalSemaphore sem;  /* whoever holds it owns the hooks */
    UBYTE *stub[HOOKS];
    UBYTE in_chain[HOOKS];
    char name[20];
};

static struct hookset *hooks;
static BOOL hooks_owned, no_text, no_debug;
#ifdef __amigaos4__
struct Library *LayersBase;  /* the SDK declares it */
#else
static struct Library *LayersBase;
#endif

static struct Library *hook_lib(LONG i)
{
    return i == H_RAWPUT ? (struct Library *)SysBase : i == H_DELLAYER ? LayersBase : (struct Library *)GfxBase;
}

static LONG hook_lvo(LONG i)
{
    static const WORD lvo[HOOKS] = {-60, -306, -810, -234, -396, -1002, -90, -516, -552, -606, -924};
    return lvo[i];
}

static void set_hook(LONG i, void (*fn)(ULONG *))
{
    struct Library *lib = hook_lib(i);
    UBYTE *s;

    if (!lib || ((i == H_SCROLLBF || i == H_FREEBM) && lib->lib_Version < 39))
        return;
    if (!(s = hooks->stub[i])) {
        if (!(s = AllocMem(STUB_SIZE, MEMF_PUBLIC)))
            return;
        CopyMem((APTR)stub_code, s, sizeof(stub_code));
        hooks->stub[i] = s;
        CacheClearU();
    }
    Disable();  /* RawPutChar is called from interrupts: no call may see half of it */
    *(ULONG *)(s + STUB_HOOK) = (ULONG)fn;
    if (!hooks->in_chain[i]) {
        /* The jump table holds JMP abs.l: the original is the address after it. */
        *(ULONG *)(s + STUB_ORIG) = *(ULONG *)((UBYTE *)lib + hook_lvo(i) + 2);
        SetFunction(lib, hook_lvo(i), (APTR)s);
        hooks->in_chain[i] = 1;
    }
    CacheClearU();
    Enable();
}

static void unhook_all(void)
{
    LONG i, k;
    BOOL busy;

    if (!hooks_owned)
        return;
    Disable();
    for (i = 0; i < HOOKS; i++) {
        UBYTE *s = hooks->stub[i];
        if (!s)
            continue;
        *(ULONG *)(s + STUB_HOOK) = 0;
        if (hooks->in_chain[i]) {
            struct Library *lib = hook_lib(i);
            APTR now = SetFunction(lib, hook_lvo(i), *(APTR *)(s + STUB_ORIG));
            if (now == (APTR)s)
                hooks->in_chain[i] = 0;
            else
                SetFunction(lib, hook_lvo(i), now);  /* someone patched on top: stay */
        }
    }
    CacheClearU();
    Enable();
    for (k = 0; k < 250; k++) {  /* nobody may be in our code when it goes */
        busy = FALSE;
        for (i = 0; i < HOOKS; i++)
            if (hooks->stub[i] && *(volatile ULONG *)(hooks->stub[i] + STUB_BUSY))
                busy = TRUE;
        if (!busy)
            break;
        Delay(1);
    }
    ReleaseSemaphore(&hooks->sem);
    hooks_owned = FALSE;
}

/* ---- text on the screen -------------------------------------------------- */

/* What Text() drew, per layer, in layer coordinates; RectFill and EraseRect
 * wipe it, ScrollRaster moves it, SetRast and DeleteLayer clear the layer.
 * Fixed width runs are kept to the character, so a Shell typing letter by
 * letter or deleting one comes out as one line. Only layers of windows count:
 * clocks and docks drawing into layers of their own would fill the store.
 *
 * Text drawn off-screen, into a rastport without a layer or with a layer of
 * its own (alone in its Layer_Info), is kept per bitmap in bitmap coordinates
 * (TXF_OFF, at most a quarter of the store). A ClipBlit or BltBitMapRastPort
 * from there into a window copies it along, so programs that draw into a
 * bitmap and copy it to their window against flicker can be read too.
 *
 * The runs are hashed by layer and by band of 16 rows, so a call looks only at
 * the runs near the rows it draws: a program painting a thousand labels into
 * one bitmap no longer walks all of them on every Text and RectFill (#93).
 * tx_cnt counts runs per layer hash, so a layer without text (a picture, a
 * font engine's glyphs) is passed over without a walk. */
#define TX_LEN 40
#define TX_BUCKETS 128
#define TX_BAND 4
#define TXF_OFF 1  /* layer is a struct BitMap: drawn off-screen */
#define TXF_NEW 2  /* just copied by a blit; tx_clear leaves it */
#define TX_OLD 64

struct tx {
    struct tx *next;
    APTR layer;       /* a window's layer, or an off-screen bitmap (TXF_OFF) */
    WORD x, y, w, h;  /* box in the layer; y is the top, not the baseline */
    UWORD cw;         /* character width of a fixed width font, 0 otherwise */
    UBYTE len, flags;
    UBYTE s[TX_LEN];
};

static struct tx *tx_pool, *tx_free, *tx_head[TX_BUCKETS];
static LONG tx_size, tx_off, tx_tall = 1;  /* tx_tall: the highest run so far */
static UWORD *tx_cnt;  /* runs per layer hash, tx_size slots */
static ULONG tx_used, tx_evicted, tx_since, tx_gen;
static struct Window *tx_old[TX_OLD];  /* open before recording started */

#define TX_ROW(y) (((LONG)(y) + 32768) >> TX_BAND)
#define TX_KEY(l, y) (((((ULONG)(l)) >> 6) + (ULONG)TX_ROW(y)) & (TX_BUCKETS - 1))
#define TX_OWN(l) (tx_cnt[((((ULONG)(l)) >> 3) ^ (((ULONG)(l)) >> 13)) & (tx_size - 1)])
#define TX_ALL(k) for (k = 0; k < TX_BUCKETS; k++)

/* The buckets that can hold runs of ly meeting rows y0..y1: those whose top
 * lies in y0 - tx_tall + 1..y1. Bucket i of n is (*first + i) & mask. */
static LONG tx_span(APTR ly, LONG y0, LONG y1, LONG *first)
{
    LONG a = TX_ROW(y0 - tx_tall + 1), b = TX_ROW(y1);

    *first = (LONG)TX_KEY(ly, y0 - tx_tall + 1);
    if (b < a)
        return 0;
    return b - a + 1 < TX_BUCKETS ? b - a + 1 : TX_BUCKETS;
}

#define TX_EACH(i, n, first) for (i = 0; i < n; i++)
#define TX_AT(i, first) (&tx_head[((first) + (i)) & (TX_BUCKETS - 1)])

static void tx_drop(struct tx **at)
{
    struct tx *e = *at;

    *at = e->next;
    e->next = tx_free;
    tx_free = e;
    tx_used--;
    TX_OWN(e->layer)--;
    if (e->flags & TXF_OFF)
        tx_off--;
}

static void tx_remove(struct tx *e)
{
    struct tx **at = &tx_head[TX_KEY(e->layer, e->y)];

    while (*at && *at != e)
        at = &(*at)->next;
    if (*at)
        tx_drop(at);
}

/* A free entry at the end of the bucket of ly's row y (the caller sets e->y
 * to it); full, the oldest goes if evict is set (not while a caller walks a
 * bucket). Off-screen text has a quarter of the store: beyond, older
 * off-screen text makes room. */
static struct tx *tx_new(APTR ly, LONG y, UBYTE flags, BOOL evict)
{
    struct tx **at, *e;
    LONG b, k;

    y = (WORD)y;  /* as e->y keeps it */
    b = TX_KEY(ly, y);

    if ((flags & TXF_OFF) && tx_off >= tx_size / 4) {
        if (!evict)
            return NULL;
        for (k = 0; k < TX_BUCKETS; k++) {
            for (at = &tx_head[(b + k) & (TX_BUCKETS - 1)]; *at && !((*at)->flags & TXF_OFF);
                 at = &(*at)->next)
                ;
            if (*at) {
                tx_drop(at);
                break;
            }
        }
    }
    if (!tx_free) {
        if (!evict)
            return NULL;
        for (k = 0; k < TX_BUCKETS && !tx_head[(b + k) & (TX_BUCKETS - 1)]; k++)
            ;
        if (k == TX_BUCKETS)
            return NULL;
        tx_drop(&tx_head[(b + k) & (TX_BUCKETS - 1)]);
        tx_evicted++;
    }
    e = tx_free;
    tx_free = e->next;
    tx_used++;
    e->next = NULL;
    e->layer = ly;
    e->y = y;
    e->flags = flags;
    TX_OWN(ly)++;
    if (flags & TXF_OFF)
        tx_off++;
    for (at = &tx_head[b]; *at; at = &(*at)->next)
        ;
    *at = e;
    return e;
}

static BOOL tx_blank(const struct tx *e)
{
    LONG i;

    for (i = 0; i < e->len; i++)
        if (e->s[i] != ' ')
            return FALSE;
    return TRUE;
}

/* The fixed width run e loses characters from..to-1; what is right of them
 * becomes an entry of its own, unless it is blank. The caller drops e when
 * nothing is left of it. */
static void tx_cut(struct tx *e, LONG from, LONG to)
{
    struct tx *r;
    LONG i;

    for (i = to; i < e->len && e->s[i] == ' '; i++)
        ;
    if (i < e->len && (r = tx_new(e->layer, e->y, e->flags & TXF_OFF, FALSE))) {
        r->cw = e->cw;
        r->y = e->y;
        r->h = e->h;
        r->x = e->x + to * e->cw;
        r->len = e->len - to;
        r->w = r->len * e->cw;
        CopyMem(e->s + to, r->s, r->len);
    }
    e->len = from;
    e->w = from * e->cw;
}

/* Text within x0..x1, y0..y1 (inclusive, layer coordinates) is gone. A box
 * that covers less than half of a run's height leaves it: an underline. */
static void tx_clear(APTR ly, LONG x0, LONG y0, LONG x1, LONG y1)
{
    struct tx **at, *e;
    LONG i, first, n = tx_span(ly, y0, y1, &first);

    if (!TX_OWN(ly))
        return;
    TX_EACH(i, n, first)
    for (at = TX_AT(i, first); (e = *at);) {
        LONG top, bottom;

        if (e->layer != ly || (e->flags & TXF_NEW)) {
            at = &e->next;
            continue;
        }
        if (!e->len) {
            tx_drop(at);
            continue;
        }
        top = y0 > e->y ? y0 : e->y;
        bottom = y1 < e->y + e->h - 1 ? y1 : e->y + e->h - 1;
        if (x1 < e->x || x0 >= e->x + e->w || (bottom - top + 1) * 2 < e->h) {
            at = &e->next;
            continue;
        }
        if (e->cw) {  /* the characters whose middle lies inside go */
            LONG half = e->cw / 2, a = x0 - e->x - half + e->cw - 1, b = x1 - e->x - half;
            a = a < 0 ? 0 : a / e->cw;
            b = b < 0 ? -1 : b / e->cw;
            if (b >= e->len)
                b = e->len - 1;
            if (a <= b)
                tx_cut(e, a, b + 1);
            if (e->len && !tx_blank(e)) {
                at = &e->next;
                continue;
            }
        }
        tx_drop(at);
    }
}

/* Fixed width runs within rows y0..y1 that straddle column x are split there. */
static void tx_split(APTR ly, LONG x, LONG y0, LONG y1)
{
    struct tx *e;
    LONG k, i, first, n = tx_span(ly, y0, y1, &first);

    TX_EACH(i, n, first)
    for (e = *TX_AT(i, first); e; e = e->next)
        if (e->layer == ly && e->cw && e->x < x && x < e->x + e->w) {
            k = (x - e->x + e->cw / 2) / e->cw;
            if (k > 0 && k < e->len)
                tx_cut(e, k, k);  /* left keeps 0..k-1, the right part is new */
        }
}

static void tx_layer_gone(APTR ly)
{
    struct tx **at;
    LONG k;

    if (!TX_OWN(ly))
        return;  /* nothing of it kept, or only of another layer with its hash */
    TX_ALL(k)
    for (at = &tx_head[k]; *at;)
        if ((*at)->layer == ly)
            tx_drop(at);
        else
            at = &(*at)->next;
}

/* Where text drawn into rp is kept: a window's layer (layer coordinates),
 * or off-screen its bitmap (bitmap coordinates, *ox and *oy added to those of
 * rp, flags TXF_OFF). NULL: not kept, like a clock's layer on a screen. */
static APTR tx_where(struct RastPort *rp, LONG *ox, LONG *oy, UBYTE *flags)
{
    struct Layer *ly = rp->Layer;

    *ox = *oy = 0;
    *flags = 0;
    if (ly && ly->Window)
        return ly;
    if (ly) {
        if (ly->front || ly->back)
            return NULL;  /* one of several: a screen's, not a drawing buffer */
        *ox = ly->bounds.MinX - ly->Scroll_X;
        *oy = ly->bounds.MinY - ly->Scroll_Y;
    }
    if (!rp->BitMap)
        return NULL;
    *flags = TXF_OFF;
    return rp->BitMap;
}

/* regs: d0-d7 are r[0..7], a0-a6 r[8..14] */
/* Text s[n] drawn in rp with its font, left edge x, top y. */
static void tx_record(struct RastPort *rp, const UBYTE *s, LONG n, LONG x, LONG y)
{
    struct TextFont *f = rp->Font;
    LONG cw, h, i, k, total = 0, piece, ox, oy;
    WORD widths[(1024 + TX_LEN - 1) / TX_LEN];
    struct tx *e;
    UBYTE off;
    APTR ly;

    if (!f || n <= 0 || !tx_pool || !(ly = tx_where(rp, &ox, &oy, &off)))
        return;
    x += ox;
    y += oy;
    if (n > 1024)
        n = 1024;
    /* Fixed width fonts may carry kerning tables too, all alike: the flag decides. */
    cw = f->tf_Flags & FPF_PROPORTIONAL ? 0 : f->tf_XSize + rp->TxSpacing;
    if (cw < 0)
        cw = 0;
    for (i = 0, k = 0; i < n; i += TX_LEN, k++) {
        piece = n - i > TX_LEN ? TX_LEN : n - i;
        widths[k] = cw ? piece * cw : TextLength(rp, (STRPTR)s + i, piece);
        total += widths[k];
    }
    if (total <= 0)
        return;
    h = f->tf_YSize;
    Forbid();
    tx_gen++;
    tx_clear(ly, x, y, x + total - 1, y + h - 1);
    if (h > tx_tall)
        tx_tall = h;
    for (i = 0, k = 0; i < n; k++) {
        piece = n - i > TX_LEN ? TX_LEN : n - i;
        e = NULL;
        if (cw) {  /* goes on where a run of the same font ends: typing */
            for (e = tx_head[TX_KEY(ly, y)]; e; e = e->next)
                if (e->layer == ly && e->cw == cw && e->y == y && e->h == h &&
                    e->x + e->w == x && e->len < TX_LEN)
                    break;
            if (e && e->len + piece > TX_LEN)
                piece = TX_LEN - e->len;
        }
        if (!e && (e = tx_new(ly, y, off, TRUE))) {
            e->x = x;
            e->h = h;
            e->cw = cw;
            e->len = 0;
            e->w = 0;
        }
        if (e) {
            LONG j;
            for (j = 0; j < piece; j++) {
                UBYTE c = s[i + j];
                e->s[e->len + j] = c < 32 || (c >= 127 && c < 160) ? '?' : c;
            }
            e->len += piece;
            e->w += cw ? piece * cw : widths[k];
            if (tx_blank(e))
                tx_remove(e);
        }
        x += cw ? piece * cw : widths[k];
        i += piece;
    }
    Permit();
}

static void h_text(ULONG *r)
{
    struct RastPort *rp = (struct RastPort *)r[9];

    if (!rp->Font || (LONG)r[0] <= 0)
        return;
    tx_record(rp, (const UBYTE *)r[8], (LONG)r[0], rp->cp_x, rp->cp_y - rp->Font->tf_Baseline);
}

static void h_fill(ULONG *r, BOOL erase)
{
    struct RastPort *rp = (struct RastPort *)r[9];
    LONG ox, oy;
    UBYTE off;
    APTR ly;

    if (!tx_pool || (!erase && (rp->DrawMode & COMPLEMENT)) || !(ly = tx_where(rp, &ox, &oy, &off)))
        return;
    Forbid();
    tx_gen++;
    tx_clear(ly, (WORD)r[0] + ox, (WORD)r[1] + oy, (WORD)r[2] + ox, (WORD)r[3] + oy);
    Permit();
}

static void h_rectfill(ULONG *r)
{
    h_fill(r, FALSE);
}

static void h_erase(ULONG *r)
{
    h_fill(r, TRUE);
}

static void h_setrast(ULONG *r)
{
    struct RastPort *rp = (struct RastPort *)r[9];
    LONG ox, oy;
    UBYTE off;
    APTR ly;

    if (tx_pool && (ly = tx_where(rp, &ox, &oy, &off))) {
        Forbid();
        tx_gen++;
        tx_layer_gone(ly);
        Permit();
    }
}

static void h_scroll(ULONG *r)
{
    struct RastPort *rp = (struct RastPort *)r[9];
    LONG dx = (WORD)r[0], dy = (WORD)r[1], x0 = (WORD)r[2], y0 = (WORD)r[3];
    LONG x1 = (WORD)r[4], y1 = (WORD)r[5], ox, oy, i, n, first;
    struct tx **at, *e, *moved = NULL;
    UBYTE off;
    APTR ly;

    if (!tx_pool || !(ly = tx_where(rp, &ox, &oy, &off)))
        return;
    x0 += ox, x1 += ox, y0 += oy, y1 += oy;
    Forbid();
    tx_gen++;
    /* Cut runs where the area starts and ends, and where the part that
     * leaves it ends: what is shifted out goes, the rest moves. */
    tx_split(ly, x0, y0, y1);
    tx_split(ly, x1 + 1, y0, y1);
    if (dx > 0)
        tx_split(ly, x0 + dx, y0, y1);
    else if (dx < 0)
        tx_split(ly, x1 + 1 + dx, y0, y1);
    n = TX_OWN(ly) ? tx_span(ly, y0, y1, &first) : 0;
    TX_EACH(i, n, first)
    for (at = TX_AT(i, first); (e = *at);) {
        if (e->layer != ly || e->x > x1 || e->x + e->w - 1 < x0 || e->y > y1 ||
            e->y + e->h - 1 < y0) {
            at = &e->next;
            continue;
        }
        if (e->x >= x0 && e->x + e->w - 1 <= x1 && e->y >= y0 && e->y + e->h - 1 <= y1) {
            e->x -= dx;
            e->y -= dy;
            if (e->x >= x0 && e->x + e->w - 1 <= x1 && e->y >= y0 && e->y + e->h - 1 <= y1) {
                if (TX_AT(0, TX_KEY(ly, e->y)) != TX_AT(i, first)) {
                    *at = e->next;  /* into another band: put back after the walk */
                    e->next = moved;
                    moved = e;
                    continue;
                }
                at = &e->next;
                continue;
            }
        }
        tx_drop(at);  /* cut by the edge or scrolled out */
    }
    while ((e = moved)) {
        moved = e->next;
        e->next = NULL;
        for (at = &tx_head[TX_KEY(ly, e->y)]; *at; at = &(*at)->next)
            ;
        *at = e;
    }
    Permit();
}

static void h_dellayer(ULONG *r)
{
    struct Layer *ly = (struct Layer *)r[9];
    LONG i;

    if (!ly || !tx_pool)
        return;
    Forbid();
    tx_gen++;
    tx_layer_gone(ly);
    if (!ly->Window && !ly->front && !ly->back && ly->rp && ly->rp->BitMap)
        tx_layer_gone(ly->rp->BitMap);  /* a drawing buffer's layer: its text goes too */
    for (i = 0; i < TX_OLD; i++)
        if (ly->Window && tx_old[i] == (struct Window *)ly->Window)
            tx_old[i] = NULL;
    Permit();
}

/* A copy of the box sx,sy (w x h) of src to dx,dy in dst: the text there is
 * gone and what src holds in the box comes along. Only from an off-screen
 * source with text: blits of anything else (a font engine's glyphs, a picture,
 * a window scrolling itself) leave the text alone, as before. */
static void tx_blit(APTR src, LONG sx, LONG sy, APTR dst, UBYTE dflags, LONG dx, LONG dy,
                    LONG w, LONG h)
{
    struct tx *e, *c, **at;
    LONG n = 0, k, i, x1 = sx + w - 1, y1 = sy + h - 1, fs, ns, fd, nd;
    BOOL known = FALSE;

    if (!TX_OWN(src))
        return;
    ns = tx_span(src, sy, y1, &fs);
    TX_EACH(i, ns, fs)
    for (e = *TX_AT(i, fs); e; e = e->next)
        if (e->layer == src) {
            known = TRUE;
            if (e->x <= x1 && e->x + e->w > sx && e->y <= y1 && e->y + e->h > sy)
                n++;
        }
    TX_ALL(k)  /* none near the box: text elsewhere in src still makes the box blank */
    for (e = tx_head[k]; e && !known; e = e->next)
        known = e->layer == src;
    if (!known)
        return;
    tx_gen++;
    /* Room first, from other layers: making it while copying could drop runs
     * being copied. */
    for (k = 0, at = &tx_head[0]; tx_size - (LONG)tx_used < n;) {
        if (!*at) {
            if (++k == TX_BUCKETS)
                break;
            at = &tx_head[k];
        } else if ((*at)->layer == src || (*at)->layer == dst)
            at = &(*at)->next;
        else {
            tx_drop(at);
            tx_evicted++;
        }
    }
    TX_EACH(i, ns, fs)
    for (e = *TX_AT(i, fs); e; e = e->next) {
        LONG a = 0, b = e->len - 1, top, bottom;

        if (e->layer != src || (e->flags & TXF_NEW) || !e->len)
            continue;
        top = sy > e->y ? sy : e->y;
        bottom = y1 < e->y + e->h - 1 ? y1 : e->y + e->h - 1;
        if (x1 < e->x || sx >= e->x + e->w || (bottom - top + 1) * 2 < e->h)
            continue;
        if (e->cw) {  /* the characters whose middle lies inside, as tx_clear */
            LONG half = e->cw / 2;
            a = sx - e->x - half + e->cw - 1;
            a = a < 0 ? 0 : a / e->cw;
            b = x1 - e->x - half;
            b = b < 0 ? -1 : b / e->cw;
            if (b >= e->len)
                b = e->len - 1;
            if (a > b)
                continue;
        } else if (e->x + e->w / 2 < sx || e->x + e->w / 2 > x1)
            continue;
        if (!(c = tx_new(dst, e->y - sy + dy, dflags | TXF_NEW, FALSE)))
            goto copied;
        c->cw = e->cw;
        c->h = e->h;
        c->x = e->x + a * e->cw - sx + dx;
        c->len = b - a + 1;
        c->w = e->cw ? c->len * e->cw : e->w;
        CopyMem(e->s + a, c->s, c->len);
    }
copied:
    tx_clear(dst, dx, dy, dx + w - 1, dy + h - 1);  /* leaves the new ones */
    nd = tx_span(dst, dy, dy + h - 1, &fd);  /* the copies' tops lie within */
    TX_EACH(i, nd, fd)
    for (at = TX_AT(i, fd); (e = *at);) {
        if (e->layer == dst && (e->flags & TXF_NEW)) {
            e->flags &= ~TXF_NEW;
            if (tx_blank(e)) {
                tx_drop(at);
                continue;
            }
        }
        at = &e->next;
    }
}

/* ClipBlit (from a rastport) and BltBitMapRastPort (from a bitmap): a0 the
 * source, d0/d1 where in it, a1 the rastport, d2/d3 where, d4/d5 the size,
 * d6 the minterm. Only plain copies count. */
static void h_blit(ULONG *r, BOOL from_rp)
{
    struct RastPort *drp = (struct RastPort *)r[9];
    LONG w = (WORD)r[4], h = (WORD)r[5], sox = 0, soy = 0, dox, doy;
    UBYTE sflags, dflags;
    APTR src, dst;

    if (!tx_pool || (r[6] & 0xff) != 0xc0 || w <= 0 || h <= 0 || !r[8] ||
        !(dst = tx_where(drp, &dox, &doy, &dflags)))
        return;
    if (from_rp) {
        if (!(src = tx_where((struct RastPort *)r[8], &sox, &soy, &sflags)) || !(sflags & TXF_OFF))
            return;
    } else
        src = (APTR)r[8];
    if (src == dst)
        return;  /* a buffer scrolling itself, maybe for ScrollRaster: h_scroll did that */
    Forbid();
    tx_blit(src, (WORD)r[0] + sox, (WORD)r[1] + soy, dst, dflags, (WORD)r[2] + dox,
            (WORD)r[3] + doy, w, h);
    Permit();
}

static void h_clipblit(ULONG *r)
{
    h_blit(r, TRUE);
}

static void h_bltrp(ULONG *r)
{
    h_blit(r, FALSE);
}

static void h_freebm(ULONG *r)
{
    if (tx_pool && r[8]) {
        Forbid();
        tx_layer_gone((APTR)r[8]);
        Permit();
    }
}

/* ---- debug output: kprintf, Enforcer, MuForce ------------------------------ */

/* RawPutChar runs anywhere, interrupts and supervisor mode included: a byte
 * into the ring under Disable, nothing else. */
#define DBG_SIZE 65536L
static UBYTE *dbg_ring;
static volatile ULONG dbg_own_total;
static volatile ULONG *dbg_count;  /* the count: in the kept block, else dbg_own_total (hooks_start) */
static UBYTE *keep_dbg;  /* the kept block's ring, see "keep" */
#define dbg_total (*dbg_count)

static void h_rawput(ULONG *r)
{
    Disable();
    dbg_ring[dbg_total & (DBG_SIZE - 1)] = (UBYTE)r[0];
    dbg_total++;
    Enable();
}

/* The store: size runs (a power of two) and as many counters. */
static BOOL tx_start(LONG size)
{
    LONG i;

    tx_pool = AllocVec(size * sizeof(struct tx), MEMF_PUBLIC | MEMF_CLEAR);
    tx_cnt = AllocVec(size * sizeof(UWORD), MEMF_PUBLIC | MEMF_CLEAR);
    if (!tx_pool || !tx_cnt) {
        FreeVec(tx_pool);
        FreeVec(tx_cnt);
        tx_pool = NULL;
        tx_cnt = NULL;
        return FALSE;
    }
    tx_size = size;
    tx_free = NULL;
    tx_used = tx_off = 0;
    tx_tall = 1;
    for (i = 0; i < TX_BUCKETS; i++)
        tx_head[i] = NULL;
    for (i = 0; i < size; i++) {
        tx_pool[i].next = tx_free;
        tx_free = &tx_pool[i];
    }
    return TRUE;
}

static void hooks_start(void)
{
    struct Screen *s;
    struct Window *w;
    ULONG lock;
    LONG i, n = 0, size;

#ifdef __amigaos4__
    /* The hooks are 68k stubs in front of 68k jump table entries: native OS4
     * callers go through interfaces and would never pass. TEXT and DEBUGLOG
     * stay off here (SYSINFO says text=0, debug=0) until they are done with
     * IExec->SetMethod(). */
    (void)s; (void)w; (void)lock; (void)i; (void)n; (void)size;
    return;
#endif
    Forbid();
    hooks = (struct hookset *)FindSemaphore((STRPTR)HOOKS_NAME);
    if (!hooks && (hooks = AllocMem(sizeof(*hooks), MEMF_PUBLIC | MEMF_CLEAR))) {
        strcpy(hooks->name, HOOKS_NAME);
        hooks->sem.ss_Link.ln_Name = hooks->name;
        AddSemaphore(&hooks->sem);  /* stays for good, like the stubs */
    }
    Permit();
    if (!hooks || hooks_owned || !AttemptSemaphore(&hooks->sem))
        return;  /* another amigentd on another port has them */
    hooks_owned = TRUE;
    if (!no_text) {
        size = AvailMem(MEMF_ANY) > 4000000 ? 4096 : AvailMem(MEMF_ANY) > 1000000 ? 1024 : 256;
        if (tx_start(size)) {
            lock = LockIBase(0);
            for (s = IntuitionBase->FirstScreen; s; s = s->NextScreen)
                for (w = s->FirstWindow; w && n < TX_OLD; w = w->NextWindow)
                    tx_old[n++] = w;
            UnlockIBase(lock);
            tx_since = now_ms();
            set_hook(H_TEXT, h_text);
            set_hook(H_RECTFILL, h_rectfill);
            set_hook(H_ERASE, h_erase);
            set_hook(H_SETRAST, h_setrast);
            set_hook(H_SCROLL, h_scroll);
            set_hook(H_SCROLLBF, h_scroll);
            set_hook(H_DELLAYER, h_dellayer);
            set_hook(H_CLIPBLIT, h_clipblit);
            set_hook(H_BLTRP, h_bltrp);
            set_hook(H_FREEBM, h_freebm);
            text_on = TRUE;
        }
    }
    if (!dbg_count)
        dbg_count = &dbg_own_total;
    if (!no_debug && (dbg_ring = keep_dbg ? keep_dbg : AllocVec(DBG_SIZE, MEMF_PUBLIC))) {
        set_hook(H_RAWPUT, h_rawput);
        debug_on = TRUE;
    }
}

static void hooks_stop(void)
{
    unhook_all();  /* waits until no task runs our hooks any more */
    FreeVec(tx_pool);
    FreeVec(tx_cnt);
    tx_pool = NULL;
    tx_cnt = NULL;
    if (dbg_ring != keep_dbg)
        FreeVec(dbg_ring);
    dbg_ring = NULL;
}

/* ---- TEXT: the front screen's text, row by row --------------------------- */

struct row {
    struct Window *win;
    LONG x, y, w, h, cw, len;
    UBYTE s[TX_LEN];
};

static int row_order(const void *a, const void *b)
{
    const struct row *p = a, *q = b;

    if (p->win != q->win)
        return 0;  /* kept in window order by the collector */
    if (p->y != q->y)
        return p->y < q->y ? -1 : 1;
    if (p->h != q->h)
        return p->h < q->h ? -1 : 1;
    return p->x < q->x ? -1 : p->x > q->x;
}

/* The runs of one window, in screen coordinates, clipped to the window. */
static LONG tx_collect(struct Window *w, struct row *out, LONG room)
{
    struct Layer *layers[2];
    LONG n = 0, k, i, b;

    layers[0] = w->WLayer;
    layers[1] = w->BorderRPort && w->BorderRPort->Layer != w->WLayer ? w->BorderRPort->Layer : NULL;
    for (k = 0; k < 2; k++) {
        struct Layer *ly = layers[k];
        struct tx *e;
        if (!ly)
            continue;
        TX_ALL(b)
        for (e = tx_head[b]; e && n < room; e = e->next) {
            LONG sx, sy, mx, my;
            if (e->layer != ly || !e->len)
                continue;
            sx = ly->bounds.MinX - ly->Scroll_X + e->x;
            sy = ly->bounds.MinY - ly->Scroll_Y + e->y;
            mx = sx + e->w / 2, my = sy + e->h / 2;
            if (mx < w->LeftEdge || mx >= w->LeftEdge + w->Width || my < w->TopEdge ||
                my >= w->TopEdge + w->Height)
                continue;  /* drawn outside, or scrolled out of a bigger layer */
            out[n].win = w;
            out[n].x = sx, out[n].y = sy, out[n].w = e->w, out[n].h = e->h, out[n].cw = e->cw;
            out[n].len = e->len;
            for (i = 0; i < e->len; i++)
                out[n].s[i] = e->s[i];
            n++;
        }
    }
    return n;
}

/* Gadget labels as rows: GadTools draws button labels on OS 3.2 (and under
 * VisualPrefs) without going through graphics' Text vector, so the hooks never
 * see them. The label is in the gadget itself; it goes in where no recorded
 * text covers that spot yet. Called with IntuitionBase locked. */
static LONG gadget_rows(struct Window *w, struct row *out, LONG n, LONG room)
{
    struct Gadget *g;
    struct TextFont *f = w->RPort ? w->RPort->Font : NULL;
    LONG count = 0, base = n;

    if (!f)
        return n;
    for (g = w->FirstGadget; g && n < room && count < 256; g = g->NextGadget, count++) {
        struct IntuiText *it = NULL;
        const UBYTE *txt;
        LONG box[4], len, tw, x, y, h = f->tf_YSize, k, cx, cy;
        BOOL centred = FALSE, covered = FALSE;

        if (g->GadgetType & GTYP_SYSGADGET || !g->GadgetText)
            continue;
        if ((g->Flags & GFLG_LABELMASK) == GFLG_LABELSTRING) {
            txt = (const UBYTE *)g->GadgetText;
            centred = TRUE;
        } else {
            if ((g->Flags & GFLG_LABELMASK) == GFLG_LABELITEXT)
                it = g->GadgetText;
            else {
                it = image_text((struct Image *)g->GadgetText);
                centred = TRUE;
            }
            if (!it || !it->IText)
                continue;
            txt = it->IText;
        }
        for (len = 0; txt[len] && len < TX_LEN; len++)
            ;
        if (!len)
            continue;
        gadget_box(w, g, box);
        tw = TextLength(w->RPort, (STRPTR)txt, len);
        for (k = 0; k < len; k++)  /* GadTools underscores mark the shortcut key */
            if (txt[k] == '_')
                tw -= TextLength(w->RPort, (STRPTR)"_", 1);
        if (centred || !it) {
            x = box[0] + (box[2] - tw) / 2;
            y = box[1] + (box[3] - h) / 2;
        } else {
            x = box[0] + it->LeftEdge;
            y = box[1] + it->TopEdge;
        }
        cx = x + tw / 2, cy = y + h / 2;
        for (k = 0; k < base && !covered; k++)
            covered = out[k].win == w && cx >= out[k].x && cx < out[k].x + out[k].w &&
                      cy >= out[k].y && cy < out[k].y + out[k].h;
        if (covered)
            continue;
        out[n].win = w;
        out[n].x = x, out[n].y = y, out[n].w = tw > 0 ? tw : len * f->tf_XSize, out[n].h = h;
        out[n].cw = 0;
        out[n].len = 0;
        for (k = 0; k < len; k++)
            if (txt[k] != '_')
                out[n].s[out[n].len++] = txt[k] < 32 ? '?' : txt[k];
        n++;
    }
    return n;
}

static UBYTE lower(UBYTE c)
{
    return (c >= 'A' && c <= 'Z') || (c >= 0xC0 && c <= 0xDE && c != 0xD7) ? c + 32 : c;
}

/* Rows of one window into t as L lines; with match, only the first line that
 * contains it (any case), and TRUE when there was one. */
static BOOL tx_lines(struct text *t, struct row *r, LONG n, const UBYTE *match)
{
    LONG i = 0, j, k;
    UBYTE line[1100];

    qsort(r, n, sizeof(*r), row_order);
    while (i < n) {
        LONG len = 0, x0 = r[i].x, end = r[i].x, y = r[i].y, h = r[i].h;
        /* Same row, close together: one line. Far apart they are columns or
         * buttons of their own, each with its own box to click. */
        for (j = i; j < n && r[j].y == y && r[j].h == h && (j == i || r[j].x - end <= 2 * h); j++) {
            LONG gap = r[j].x - end, spaces;
            if (j > i && gap > 1) {
                spaces = r[j].cw ? (gap + r[j].cw / 2) / r[j].cw : 1;
                if (spaces > 40)
                    spaces = 3;  /* columns far apart: a few spaces tell enough */
                while (spaces-- > 0 && len < 1024)
                    line[len++] = ' ';
            }
            for (k = 0; k < r[j].len && len < 1024; k++)
                line[len++] = r[j].s[k];
            if (r[j].x + r[j].w > end)
                end = r[j].x + r[j].w;
        }
        while (len && line[len - 1] == ' ')
            len--;
        line[len] = 0;
        if (len) {
            if (match) {
                LONG m = strlen((const char *)match), a;
                for (a = 0; a + m <= len; a++) {
                    for (k = 0; k < m && lower(line[a + k]) == lower(match[k]); k++)
                        ;
                    if (k == m)
                        break;
                }
                if (a + m > len) {
                    i = j;
                    continue;
                }
            }
            {
                LONG box[4];
                box[0] = x0, box[1] = y, box[2] = end - x0, box[3] = h;
                t_chr(t, 'L');
                t_tab(t);
                t_hex(t, (ULONG)r[i].win);
                t_box(t, box);
                t_tab(t);
                t_str(t, line, FALSE);
                t_chr(t, '\n');
            }
            if (match)
                return TRUE;
        }
        i = j;
    }
    return FALSE;
}

static BOOL tx_is_old(struct Window *w)
{
    LONG i;

    for (i = 0; i < TX_OLD; i++)
        if (tx_old[i] == w)
            return TRUE;
    return FALSE;
}

/* Text of the front screen, window by window front to back. With match only
 * the first line that has it; returns whether one did. */
static BOOL screen_text(struct text *t, const UBYTE *match)
{
    struct Screen *s;
    struct Layer *l;
    struct row *rows = tx_size ? AllocVec(tx_size * sizeof(struct row), MEMF_ANY) : NULL;
    ULONG lock;
    LONG n;
    BOOL found = FALSE;

    if (!match) {
        t_chr(t, 'I');
        t_tab(t);
        t_num(t, tx_pool ? (LONG)((now_ms() - tx_since) / 1000) : -1);
        t_tab(t);
        t_num(t, tx_evicted);
        t_tab(t);
        t_num(t, tx_used);
        t_tab(t);
        t_num(t, tx_size);
        t_chr(t, '\n');
    }
    if (!tx_pool)
        return FALSE;
    if (!rows) {
        t->broke = TRUE;
        return FALSE;
    }
    lock = LockIBase(0);
    s = IntuitionBase->FirstScreen;
    for (l = s->LayerInfo.top_layer; l && !found; l = l->back) {
        struct Window *w;
        LONG box[4];
        BOOL mon;

        for (w = s->FirstWindow; w && w != (struct Window *)l->Window; w = w->NextWindow)
            ;
        if (!w || l != w->WLayer)
            continue;
        /* amigent-monitor's log repeats what the agent looks for: no match there */
        mon = mon_task && w->UserPort && w->UserPort->mp_SigTask == mon_task;
        if (match && mon)
            continue;
        if (!match) {
            box[0] = w->LeftEdge, box[1] = w->TopEdge, box[2] = w->Width, box[3] = w->Height;
            t_chr(t, 'W');
            t_tab(t);
            t_hex(t, (ULONG)w);
            t_box(t, box);
            t_tab(t);
            if (w == IntuitionBase->ActiveWindow) t_chr(t, 'a');
            if (w->Flags & WFLG_BACKDROP) t_chr(t, 'b');
            if (tx_is_old(w)) t_chr(t, 'o');
            if (mon) t_chr(t, 'm');
            t_tab(t);
            t_str(t, w->Title, FALSE);
            t_chr(t, '\n');
        }
        Forbid();  /* the hooks change the runs under Forbid only */
        n = tx_collect(w, rows, tx_size);
        Permit();
        n = gadget_rows(w, rows, n, tx_size);
        found = tx_lines(t, rows, n, match);
    }
    UnlockIBase(lock);
    FreeVec(rows);
    return found;
}

/* Another amigentd (on another port) may have had the hooks when this one
 * started; once it is gone they are free. Asked for text or debug output,
 * try again, at most every ten seconds. */
static void hooks_again(void)
{
    static ULONG last;
    static volatile BOOL trying;
    BOOL mine = FALSE;

    if (hooks_owned)
        return;
    Forbid();
    if (!trying && now_ms() - last > 10000) {
        trying = mine = TRUE;
        last = now_ms();
    }
    Permit();
    if (!mine)
        return;
    hooks_start();
    trying = FALSE;
}

static BOOL c_screen_text(struct link *l)
{
    struct text t = {0};

    hooks_again();
    screen_text(&t, NULL);
    return c_text(l, &t);
}

/* ---- WAIT: until a window or a text turns up, or goes ----------------------- */

/* arg: 1 window appears, 2 window gone, 3 text appears, 4 text gone; +8 for 1:
 * only a window that was not there yet; +16 with 8: not there yet means not
 * among the y window addresses (u32 each) that follow the pattern, as the
 * client saw them before it started a program. w = timeout in seconds (at
 * most 3600). */
#define WAIT_SEEN 32

static struct Window *find_window(const UBYTE *pat, struct Window **seen, LONG nseen, struct text *t)
{
    struct Screen *scr;
    struct Window *win, *found = NULL;
    ULONG lock = LockIBase(0);
    LONG k;

    for (scr = IntuitionBase->FirstScreen; scr && !found; scr = scr->NextScreen)
        for (win = scr->FirstWindow; win && !found; win = win->NextWindow) {
            if (!win->Title || !MatchPatternNoCase((STRPTR)pat, win->Title))
                continue;
            for (k = 0; k < nseen && seen[k] != win; k++)
                ;
            if (k < nseen)
                continue;
            found = win;
            if (t) {
                LONG box[4];
                box[0] = win->LeftEdge, box[1] = win->TopEdge, box[2] = win->Width, box[3] = win->Height;
                t_chr(t, 'W');
                t_tab(t);
                t_hex(t, (ULONG)win);
                t_box(t, box);
                t_tab(t);
                if (win == IntuitionBase->ActiveWindow) t_chr(t, 'a');
                if (scr != IntuitionBase->FirstScreen) t_chr(t, 'h');  /* on a screen behind */
                t_tab(t);
                t_str(t, win->Title, FALSE);
                t_chr(t, '\n');
            }
        }
    UnlockIBase(lock);
    return found;
}

/* The pattern for a window title, as ACTIVATEWINDOW takes it. */
static UBYTE *title_pattern(const UBYTE *arg)
{
    LONG n = strlen((const char *)arg);
    UBYTE *src = AllocVec(2 * n + 5, MEMF_ANY), *pat = AllocVec(4 * n + 12, MEMF_ANY), *q;
    const UBYTE *a;
    BOOL wild = FALSE;

    if (src && pat) {
        for (a = arg; *a; a++)
            if (strchr("#?*()|~[]%'", *a))
                wild = TRUE;
        q = src;
        if (!wild)
            *q++ = '#', *q++ = '?';
        for (a = arg; *a; a++)
            if (*a == '*')
                *q++ = '#', *q++ = '?';
            else
                *q++ = *a;
        if (!wild)
            *q++ = '#', *q++ = '?';
        *q = 0;
        if (ParsePatternNoCase(src, pat, 4 * n + 12) < 0) {
            FreeVec(pat);
            pat = NULL;
        }
    } else {
        FreeVec(pat);
        pat = NULL;
    }
    FreeVec(src);
    return pat;
}

static BOOL c_wait(struct link *l, LONG how, UWORD len, UWORD known, UWORD secs)
{
    struct Window *seen[WAIT_SEEN];
    struct text t = {0};
    BOOL alive, got = FALSE;
    LONG nseen = 0, kind = how & 7;
    ULONG start = now_ms(), gen = ~0UL;
    UBYTE *pat = NULL;
    char *arg = c_name(l, len, &alive);
    static const char *const wait_what[] = {"wait", "wait for window", "wait till gone",
                                            "wait for text", "wait till no text"};

    if (alive)
        mon_say('C', wait_what[kind <= 4 ? kind : 0], arg);
    if (!alive)
        return FALSE;
    if (how & 16) {  /* the windows the client knew: they don't count as new */
        LONG k;
        for (k = 0; k < known; k++) {
            UBYTE b[4];
            if (!l_recv(l, b, 4, IO_SECONDS)) {
                FreeVec(arg);
                return FALSE;
            }
            if (nseen < WAIT_SEEN)
                seen[nseen++] = (struct Window *)((ULONG)b[0] << 24 | (ULONG)b[1] << 16 |
                                                  (ULONG)b[2] << 8 | b[3]);
        }
    }
    if (!arg)
        return c_fault(l, ERROR_NO_FREE_STORE);
    if (secs > 3600)
        secs = 3600;
    if (kind < 1 || kind > 4 || !len) {
        FreeVec(arg);
        return c_fail(l, 1, "bad wait");
    }
    if (kind >= 3)
        hooks_again();
    if (kind >= 3 && !tx_pool) {
        FreeVec(arg);
        return c_fail(l, 1, "no text recording");
    }
    if (kind <= 2 && !(pat = title_pattern((UBYTE *)arg))) {
        FreeVec(arg);
        return c_fail(l, 1, "bad pattern");
    }
    if (kind == 1 && (how & 8) && !(how & 16)) {  /* only new ones: remember those there */
        struct Screen *scr;
        struct Window *win;
        ULONG lock = LockIBase(0);
        for (scr = IntuitionBase->FirstScreen; scr; scr = scr->NextScreen)
            for (win = scr->FirstWindow; win && nseen < WAIT_SEEN; win = win->NextWindow)
                if (win->Title && MatchPatternNoCase((STRPTR)pat, win->Title))
                    seen[nseen++] = win;
        UnlockIBase(lock);
    }
    for (;;) {
        if (kind == 1)
            got = find_window(pat, seen, nseen, &t) != NULL;
        else if (kind == 2)
            got = find_window(pat, NULL, 0, NULL) == NULL;
        else if (tx_gen != gen || kind == 4) {
            gen = tx_gen;
            t.len = 0;
            got = screen_text(&t, (UBYTE *)arg);
            if (kind == 4)
                got = !got;
        }
        if (got || t.broke)
            break;
        t.len = 0;
        if (secs && now_ms() - start >= secs * 1000UL)
            break;
        if (wait_ms(100, SIGBREAKF_CTRL_C) & SIGBREAKF_CTRL_C) {
            FreeVec(t.buf);
            FreeVec(pat);
            FreeVec(arg);
            return FALSE;
        }
    }
    FreeVec(pat);
    FreeVec(arg);
    if (!got) {
        FreeVec(t.buf);
        return c_fail(l, 2, "timeout");
    }
    if (kind == 2 || kind == 4)
        t.len = 0;
    return c_text(l, &t);
}

/* ---- TREE: a whole folder in one answer ------------------------------------ */

/* Lines as DIR has them, with the path below the folder as name; arg 1 adds the
 * CRC-32 of each file. w = most entries (0: 50000). Folders that can't be read
 * come as "ERR", path, the error text. */
#define TREE_DEPTH D_FIBS  /* a FileInfoBlock of the proxy for each level */

static LONG crc_file(BPTR dir, const char *path, ULONG *out, UBYTE *buf)
{
    ULONG crc = 0xFFFFFFFF;
    BPTR fh = d_open(path, MODE_OLDFILE, dir);
    LONG n, i;

    if (!fh)
        return IoErr();
    while ((n = d_read(fh, buf, CHUNK)) > 0)
        for (i = 0; i < n; i++)
            crc = crc_table[(crc ^ buf[i]) & 0xFF] ^ (crc >> 8);
    d_close(fh);
    if (n < 0)
        return IoErr();
    *out = ~crc;
    return 0;
}

static BOOL c_tree(struct link *l, BOOL with_crc, UWORD len, UWORD most)
{
    struct FileInfoBlock *fib[TREE_DEPTH];
    BPTR locks[TREE_DEPTH];
    LONG depth = 0, count = 0, err = 0, plen[TREE_DEPTH + 1], i;
    UBYTE *buf = NULL;  /* buf and the FileInfoBlocks are the proxy's, see FILEWAIT */
    char *full = AllocVec(1024, MEMF_ANY);
    struct text t = {0};
    BOOL alive, more = FALSE;
    char *path = c_name(l, len, &alive);

    if (alive)
        mon_say('C', "tree", path);
    for (i = 0; i < TREE_DEPTH; i++)
        fib[i] = NULL;
    if (!alive) {
        FreeVec(full);
        return FALSE;
    }
    if (!most)
        most = 50000;
    crc_init();
    if (with_crc)
        buf = d_buf();
    if (!path || !full || (with_crc && !buf) || !(fib[0] = d_fib(0)))
        err = ERROR_NO_FREE_STORE;
    else if (!(locks[0] = d_lock(path, SHARED_LOCK, 0)))
        err = IoErr();
    else if (!d_examine(locks[0], 0) || fib[0]->fib_DirEntryType <= 0) {
        err = d_hung() ? ERROR_HUNG : fib[0]->fib_DirEntryType <= 0 ? ERROR_OBJECT_WRONG_TYPE : IoErr();
        d_unlock(locks[0]);
    } else {
        full[0] = 0;  /* the path below the top, '/' between the parts */
        plen[0] = 0;
        depth = 1;
    }
    while (depth > 0) {
        struct FileInfoBlock *f = fib[depth - 1];
        BPTR here = locks[depth - 1];
        LONG at, k;
        BOOL dir;

        if (d_hung() || !d_exnext(here, depth - 1)) {
            if (IoErr() != ERROR_NO_MORE_ENTRIES && !d_hung()) {
                t_str(&t, (const UBYTE *)"ERR", FALSE);
                t_tab(&t);
                t_str(&t, (const UBYTE *)full, FALSE);
                t_tab(&t);
                t_num(&t, IoErr());
                t_chr(&t, '\n');
            }
            d_unlock(here);
            depth--;
            full[plen[depth]] = 0;
            continue;
        }
        if (count++ >= most) {
            more = TRUE;
            while (depth > 0)
                d_unlock(locks[--depth]);
            break;
        }
        at = plen[depth - 1];
        if (at)
            full[at++] = '/';
        for (k = 0; f->fib_FileName[k] && at < 1000; k++)
            full[at++] = f->fib_FileName[k];
        full[at] = 0;
        dir = f->fib_DirEntryType > 0 && f->fib_DirEntryType != ST_SOFTLINK;
        t_str(&t, (const UBYTE *)(dir ? "DIR" : "FILE"), FALSE);
        t_tab(&t);
        t_str(&t, (const UBYTE *)full, FALSE);
        t_tab(&t);
        t_num(&t, dir ? 0 : f->fib_Size);
        t_tab(&t);
        t_hex(&t, f->fib_Protection);
        t_tab(&t);
        t_date(&t, &f->fib_Date);
        if (with_crc && !dir) {
            ULONG crc = 0;
            LONG e = crc_file(here, f->fib_FileName, &crc, buf);

            t_tab(&t);
            if (e)
                t_chr(&t, '-');
            else
                t_hex(&t, crc);
        }
        t_chr(&t, '\n');
        if (dir && depth < TREE_DEPTH && !d_hung()) {
            BPTR sub = d_lock(f->fib_FileName, SHARED_LOCK, here);

            if (sub && !fib[depth])
                fib[depth] = d_fib(depth);
            if (sub && fib[depth] && d_examine(sub, depth)) {
                locks[depth] = sub;
                plen[depth] = at;
                depth++;
            } else {
                d_unlock(sub);
                t_str(&t, (const UBYTE *)"ERR", FALSE);
                t_tab(&t);
                t_str(&t, (const UBYTE *)full, FALSE);
                t_tab(&t);
                t_num(&t, IoErr());
                t_chr(&t, '\n');
            }
        }
        full[plen[depth - 1]] = 0;
    }
    if (more)
        t_str(&t, (const UBYTE *)"MORE\n", FALSE);
    FreeVec(full);
    FreeVec(path);
    if (d_hung())
        err = ERROR_HUNG;
    if (err) {
        FreeVec(t.buf);
        return c_fault(l, err);
    }
    return c_text(l, &t);
}

/* ---- DEBUGLOG: what went through RawPutChar -------------------------------- */

/* w/h = the count to start from (high/low word), as the last answer told;
 * answers u32 count now, u32 length, the bytes since then (at most the ring).
 * 0xFFFFFFFF asks for the count alone. */
static BOOL c_debuglog(struct link *l, ULONG since)
{
    UBYTE head[9], *copy;
    ULONG total, from, n, i;
    BOOL ok;

    hooks_again();
    if (!dbg_ring)
        return c_fail(l, 1, "no debug capture");
    total = dbg_total;
    from = since == 0xFFFFFFFFUL ? total : since > total || total - since > DBG_SIZE ? (total > DBG_SIZE ? total - DBG_SIZE : 0) : since;
    n = total - from;
    if (!(copy = AllocVec(n + 1, MEMF_ANY)))
        return c_fault(l, ERROR_NO_FREE_STORE);
    for (i = 0; i < n; i++)
        copy[i] = dbg_ring[(from + i) & (DBG_SIZE - 1)];
    head[0] = 0;
    be32(head + 1, total);
    be32(head + 5, n);
    ok = l_send(l, head, 9, IO_SECONDS) && l_send(l, copy, n, IO_SECONDS);
    FreeVec(copy);
    return ok;
}

/* ---- flight recorder and Workbench programs: pure pieces ----------------- */

/* Nothing in here calls the OS, so tests/test_flight_c.py builds it on the PC. */

#define FL_TASKS 5    /* tasks a snapshot keeps */
#define FL_NAME 24
#define FL_SLOTS 64   /* tasks a window tells apart */
#define FL_RING 40    /* snapshots kept: 6 minutes at 10 s, more when calm */

#define FLF_FINE 1     /* sampled finely: something odd went on */
#define FLF_LOAD 2     /* one task took nearly all the time */
#define FLF_HOG 4      /* a task above priority 0 ran without waiting */
#define FLF_STARVE 8   /* a task that wanted the CPU got none */
#define FLF_MEMDROP 16 /* free memory fell fast */
#define FLF_GAP 32     /* the sampler got no time for long: Disable, Forbid, or a task above 30 */
#define FLF_STUCK 64   /* a file system left a request untouched */
#define FLF_START 128  /* the first window after amigentd started */

struct fl_slot {       /* one task during a window */
    ULONG task, sigwait;
    UWORD got, wanted; /* samples it ran / it was ready to */
    BYTE pri;
    UBYTE state;       /* 'r' ready, 'w' waits, 'g' gone, at the window's end */
    char name[FL_NAME];
};

struct fl_task {
    ULONG task, sigwait;
    UWORD got, wanted;
    BYTE pri;
    UBYTE state;
    char name[FL_NAME];
};

struct fl_snap {
    ULONG seq, ms, clock;      /* ms since amigentd started; clock in s since 1978 */
    ULONG chip, fast, largest; /* free memory */
    UWORD samples, idle, tick, gap;  /* gap: longest the sampler was late, in ms (65535 is more) */
    UWORD requests, flags;
    UWORD ntasks, pad;
    struct fl_task tasks[FL_TASKS];
    char front[24], active[24], last[40], devices[64], stuck[40];
};

struct fl_ring {
    struct fl_snap snap[FL_RING];
    LONG head, count;          /* head: where the next one goes */
    ULONG seq;
};

/* The place for the next snapshot, cleared and numbered; the oldest goes. */
static struct fl_snap *fl_push(struct fl_ring *r)
{
    struct fl_snap *s = &r->snap[r->head];
    UBYTE *p = (UBYTE *)s;
    ULONG i;

    for (i = 0; i < sizeof(*s); i++)
        p[i] = 0;
    s->seq = ++r->seq;
    r->head = (r->head + 1) % FL_RING;
    if (r->count < FL_RING)
        r->count++;
    return s;
}

/* Snapshot i, 0 the oldest kept. */
static struct fl_snap *fl_at(struct fl_ring *r, LONG i)
{
    if (i < 0 || i >= r->count)
        return 0;
    return &r->snap[(r->head - r->count + i + FL_RING) % FL_RING];
}

/* The slot of task, a new one if there is room; -1 when full. */
static LONG fl_slot(struct fl_slot *slot, LONG *used, ULONG task)
{
    LONG k;

    for (k = 0; k < *used; k++)
        if (slot[k].task == task)
            return k;
    if (*used >= FL_SLOTS)
        return -1;
    k = (*used)++;
    slot[k].task = task;
    slot[k].got = slot[k].wanted = 0;
    slot[k].sigwait = 0;
    slot[k].pri = 0;
    slot[k].state = 'r';
    slot[k].name[0] = 0;
    return k;
}

/* What a window says: flags, and the tasks worth keeping into out (at most
 * FL_TASKS): those that got no time though they wanted it, the highest
 * priority one that ran, then the busiest. free_before 0: no earlier window. */
static UWORD fl_judge(const struct fl_slot *slot, LONG used, UWORD samples, UWORD idle,
                      ULONG free_before, ULONG free_now, struct fl_task *out, UWORD *nout)
{
    UBYTE pick[FL_SLOTS];
    UWORD flags = 0;
    LONG k, j, n = 0, top = -1;
    ULONG drop;

    for (k = 0; k < used; k++)
        pick[k] = 0;
    if (samples >= 10) {
        for (k = 0; k < used; k++) {
            if ((ULONG)slot[k].got * 100 >= (ULONG)samples * 90)
                flags |= FLF_LOAD;
            if (slot[k].pri > 0 && (ULONG)slot[k].got * 100 >= (ULONG)samples * 95 && !idle)
                flags |= FLF_HOG;
            if (!slot[k].got && (ULONG)slot[k].wanted * 100 >= (ULONG)samples * 80) {
                flags |= FLF_STARVE;
                if (n < 2) {
                    pick[k] = 1;
                    n++;
                }
            }
        }
    }
    for (k = 0; k < used; k++)  /* the highest priority that ran */
        if (slot[k].got && (top < 0 || slot[k].pri > slot[top].pri))
            top = k;
    if (top >= 0 && !pick[top]) {
        pick[top] = 1;
        n++;
    }
    while (n < FL_TASKS) {  /* then the busiest */
        LONG best = -1;
        for (k = 0; k < used; k++)
            if (!pick[k] && slot[k].got && (best < 0 || slot[k].got > slot[best].got))
                best = k;
        if (best < 0)
            break;
        pick[best] = 1;
        n++;
    }
    *nout = 0;
    for (;;) {  /* out by time got, most first; starved ones last */
        LONG best = -1;
        for (k = 0; k < used; k++)
            if (pick[k] == 1 && (best < 0 || slot[k].got > slot[best].got))
                best = k;
        if (best < 0 || *nout >= FL_TASKS)
            break;
        pick[best] = 2;
        out[*nout].task = slot[best].task;
        out[*nout].sigwait = slot[best].sigwait;
        out[*nout].got = slot[best].got;
        out[*nout].wanted = slot[best].wanted;
        out[*nout].pri = slot[best].pri;
        out[*nout].state = slot[best].state;
        for (j = 0; j < FL_NAME - 1 && slot[best].name[j]; j++)
            out[*nout].name[j] = slot[best].name[j];
        out[*nout].name[j] = 0;
        (*nout)++;
    }
    if (free_before && free_now < free_before) {
        drop = free_before - free_now;
        if (drop >= 65536 && drop >= free_before / 8)
            flags |= FLF_MEMDROP;
    }
    return flags;
}

/* Finely after something odd, for the next 6 windows; LOAD counts only when it
 * lasts two windows in a row. *calm counts windows down, *loaded the LOADs. */
static BOOL fl_fine(UWORD flags, LONG *calm, LONG *loaded)
{
    *loaded = flags & FLF_LOAD ? *loaded + 1 : 0;
    if ((flags & (FLF_HOG | FLF_STARVE | FLF_MEMDROP | FLF_GAP | FLF_STUCK)) || *loaded >= 2)
        *calm = 6;
    else if (*calm > 0)
        (*calm)--;
    return *calm > 0;
}

/* A Workbench program's start message, found on its stack: the C startup keeps
 * it there for main(0, msg). lo..hi are the bytes to look at (even), port the
 * process's pr_MsgPort. rd32 and rd16 read memory, ram(at, n) says whether n
 * bytes at at are RAM. 0 when none fits. */
#define WB_PROCESS 20  /* offsets in struct WBStartup */
#define WB_SEGMENT 24
#define WB_NUMARGS 28
#define WB_ARGLIST 36
#define WB_SIZE 40

static ULONG wb_scan(ULONG lo, ULONG hi, ULONG port, ULONG (*rd32)(ULONG), UWORD (*rd16)(ULONG),
                     BOOL (*ram)(ULONG, ULONG))
{
    ULONG at, v, n, args, seg;
    UBYTE type;

    for (at = lo & ~1UL; at + 4 <= hi; at += 2) {
        v = rd32(at);
        if (!v || (v & 1) || !ram(v, WB_SIZE))
            continue;
        if (rd32(v + WB_PROCESS) != port)
            continue;
        type = (UBYTE)(rd16(v + 8) >> 8);  /* ln_Type */
        if (type != 5 && type != 7)        /* NT_MESSAGE, NT_REPLYMSG */
            continue;
        if (rd16(v + 18) < WB_SIZE)        /* mn_Length */
            continue;
        n = rd32(v + WB_NUMARGS);
        args = rd32(v + WB_ARGLIST);
        seg = rd32(v + WB_SEGMENT);
        if (n < 1 || n > 1000 || !args || (args & 1) || !ram(args, 8) || !seg || !ram(seg << 2, 8))
            continue;
        return v;
    }
    return 0;
}

/* ---- end of the pure pieces ---------------------------------------------- */

/* ---- protocol 6: what is loaded, and reading memory -------------------- */

/* One line per library, device or resource:
 * L|D|R  name  version  revision  open count  base  neg size  pos size  id string */
static void t_libs(struct text *t, char kind, struct List *list)
{
    struct Node *n;

    for (n = list->lh_Head; n->ln_Succ; n = n->ln_Succ) {
        struct Library *lib = (struct Library *)n;

        t_chr(t, kind);
        t_tab(t);
        t_str(t, (const UBYTE *)(n->ln_Name ? n->ln_Name : "?"), FALSE);
        t_tab(t);
        if (kind == 'R' && n->ln_Type != NT_LIBRARY && n->ln_Type != NT_RESOURCE) {
            /* some resources are a bare node, without library fields */
            t_add(t, "0\t0\t0\t", 6);
            t_hex(t, (ULONG)n);
            t_add(t, "\t0\t0\t\n", 6);
            continue;
        }
        t_num(t, lib->lib_Version);
        t_tab(t);
        t_num(t, lib->lib_Revision);
        t_tab(t);
        t_num(t, lib->lib_OpenCnt);
        t_tab(t);
        t_hex(t, (ULONG)lib);
        t_tab(t);
        t_num(t, lib->lib_NegSize);
        t_tab(t);
        t_num(t, lib->lib_PosSize);
        t_tab(t);
        /* In RAM, or in a classic Kickstart ROM (0xF80000 to 16 MB). Not
         * "anything from 0xF80000 up": on AmigaOS 4 every address is above
         * that, and a stray id string there took amigentd down (DSI). */
        if (lib->lib_IdString && (ram_ok((ULONG)lib->lib_IdString, 1) ||
                                  ((ULONG)lib->lib_IdString >= 0xF80000UL &&
                                   (ULONG)lib->lib_IdString < 0x1000000UL && !os4_here())))
            t_str(t, (const UBYTE *)lib->lib_IdString, FALSE);
        t_chr(t, '\n');
    }
}

/* Where a running program's code is (#82): the Shell's cli_Module; for a
 * Workbench start the segment Workbench keeps (sm_Segment of the start
 * message, found on the program's stack); else what CreateNewProc() put in
 * pr_SegList. All of it under Forbid, reading only. */
struct prog {
    BPTR seg;
    const char *how;  /* "cli", "wb" or "proc" */
    char cmd[64];     /* the command, or the Workbench tool's name */
    char from[32];    /* the volume its directory is on, with a colon */
};

/* AmigaOS 4 here, native or under its 68k emulation: exec 52 and later
 * (MorphOS says 50, AROS 50 or 51). Everything there lives above 16 MB, and
 * there is no Kickstart ROM at 0xF80000. */
static BOOL os4_here(void)
{
#ifdef __amigaos4__
    return TRUE;
#else
    static BYTE known = -1;

    if (known < 0)
        known = SysBase->LibNode.lib_Version >= 52 && !FindResident("MorphOS");
    return known;
#endif
}

static BOOL ram_ok(ULONG at, ULONG n)
{
#ifdef __amigaos4__
    /* TypeOfMem() also says yes for pages that are not mapped: ask the MMU too. */
    return at >= 0x400 && TypeOfMem((APTR)at) && TypeOfMem((APTR)(at + n - 1)) && os4_readable(at, n);
#else
    return at >= 0x400 && TypeOfMem((APTR)at) && TypeOfMem((APTR)(at + n - 1));
#endif
}

/* The BSTR of the command a Shell process runs, checked all the way; NULL if
 * there is none or a pointer on the way is not in RAM. */
static const UBYTE *cli_command(struct Process *pr)
{
    struct CommandLineInterface *cli = BADDR(pr->pr_CLI);
    const UBYTE *cmd;

    if (!pr->pr_CLI || !ram_ok((ULONG)cli, sizeof(*cli)) || !cli->cli_CommandName)
        return NULL;
    cmd = BADDR(cli->cli_CommandName);
    if (!ram_ok((ULONG)cmd, 1) || !ram_ok((ULONG)cmd, cmd[0] + 1))
        return NULL;
    return cmd;
}

static ULONG rd32m(ULONG at)
{
    return *(ULONG *)at;
}

static UWORD rd16m(ULONG at)
{
    return *(UWORD *)at;
}

static void copy_name(char *out, LONG size, const UBYTE *s, LONG n)
{
    LONG k;

    if (!s) {  /* a window without a title: on a classic Amiga 0 is chip RAM, on OS4 a DSI */
        out[0] = 0;
        return;
    }
    for (k = 0; k < n && k < size - 1 && s[k]; k++)
        out[k] = s[k] == '\t' || s[k] < ' ' ? ' ' : s[k];
    out[k] = 0;
}

/* The volume a lock is on, "Work:"; "" when it can't be told. */
static void lock_volume(BPTR lock, char *out, LONG size)
{
    struct FileLock *fl = BADDR(lock);
    struct DosList *v;
    UBYTE *n;
    LONG k;

    out[0] = 0;
    if (!lock || !ram_ok((ULONG)fl, sizeof(*fl)))
        return;
    v = BADDR(fl->fl_Volume);
    if (!ram_ok((ULONG)v, sizeof(*v)) || v->dol_Type != DLT_VOLUME)
        return;
    n = BADDR(v->dol_Name);
    if (!ram_ok((ULONG)n, 1) || !ram_ok((ULONG)n, n[0] + 1))
        return;
    copy_name(out, size - 1, n + 1, n[0]);
    k = strlen(out);
    out[k] = ':';
    out[k + 1] = 0;
}

static void prog_of(struct Process *pr, struct prog *pg)
{
    struct Task *task = &pr->pr_Task;

    pg->seg = 0;
    pg->how = "proc";
    pg->cmd[0] = pg->from[0] = 0;
    if (pr->pr_CLI) {
        /* Every BPTR checked before it is followed: the flight recorder comes
         * here for every process every window, also for those half set up or
         * on their way out, and on AmigaOS 4 a stray one took the system down. */
        struct CommandLineInterface *cli = BADDR(pr->pr_CLI);
        const UBYTE *cmd = NULL;

        pg->how = "cli";
        if (ram_ok((ULONG)cli, sizeof(*cli))) {
            cmd = cli->cli_CommandName ? BADDR(cli->cli_CommandName) : NULL;
            pg->seg = cli->cli_Module;
            if (cmd && ram_ok((ULONG)cmd, 1) && cmd[0] && ram_ok((ULONG)cmd, cmd[0] + 1))
                copy_name(pg->cmd, sizeof(pg->cmd), cmd + 1, cmd[0]);
        }
    } else if (task != SysBase->ThisTask &&
#ifndef __amigaos4__
               /* Under OS4's 68k emulation ram_ok() can't ask the MMU, and a
                * stray word on a stack that looks like a pointer into an
                * unmapped page is a DSI: no scan there (amigentd 1.7.0 crashed so). */
               !os4_here() &&
#endif
               task->tc_SPReg >= task->tc_SPLower &&
               task->tc_SPReg < task->tc_SPUpper) {
        ULONG hi = (ULONG)task->tc_SPUpper, lo = (ULONG)task->tc_SPReg;
        struct WBStartup *wb;

        if (hi - lo > 1024)  /* main(0, msg) is called right at the start */
            lo = hi - 1024;
        wb = (struct WBStartup *)wb_scan(lo, hi, (ULONG)&pr->pr_MsgPort, rd32m, rd16m, ram_ok);
        if (wb) {
            struct WBArg *arg = wb->sm_ArgList;

            pg->seg = wb->sm_Segment;
            pg->how = "wb";
            if (arg->wa_Name && ram_ok((ULONG)arg->wa_Name, 64))
                copy_name(pg->cmd, sizeof(pg->cmd), (const UBYTE *)arg->wa_Name, 63);
            lock_volume(arg->wa_Lock, pg->from, sizeof(pg->from));
        }
    }
#ifdef __amigaos4__
    if (!pg->seg && pr->pr_CurrentSeg) {  /* OS4 keeps the running code's seglist here */
        pg->seg = pr->pr_CurrentSeg;
        pg->how = pr->pr_CLI ? "cli" : "proc";
    }
#else
    if (!pg->seg && pr->pr_SegList) {  /* CreateNewProc(), also a program that detached */
        BPTR *array = BADDR(pr->pr_SegList);
        if (ram_ok((ULONG)array, 16) && array[0] >= 3 && array[0] < 16)
            pg->seg = array[3];
        pg->how = pr->pr_CLI ? "cli" : "proc";
    }
#endif
    if (!pg->from[0])
        lock_volume(pr->pr_HomeDir, pg->from, sizeof(pg->from));
}

/* When amigentd first saw each program, for "since when": by task and seglist. */
#define SEEN_MAX 64
static struct {
    struct Task *task;
    BPTR seg;
    ULONG first;
    UBYTE pass;
} prog_seen[SEEN_MAX];
static ULONG seen_first;  /* now_ms() of the first look, 0 before */
static UBYTE seen_pass;

static LONG seen_mark(struct Task *task, BPTR seg, ULONG now)
{
    LONG k, free = -1, old = 0;

    for (k = 0; k < SEEN_MAX; k++) {
        if (prog_seen[k].task == task && prog_seen[k].seg == seg) {
            prog_seen[k].pass = seen_pass;
            return k;
        }
        if (!prog_seen[k].task && free < 0)
            free = k;
        if (prog_seen[k].first < prog_seen[old].first)
            old = k;
    }
    k = free >= 0 ? free : old;
    prog_seen[k].task = task;
    prog_seen[k].seg = seg;
    prog_seen[k].first = now;
    prog_seen[k].pass = seen_pass;
    return k;
}

/* H  process  command  hunk  start  size  how  task  from  seconds  early
 * The code of programs that run, so the PC can name an address (a guru's, a
 * debugger's) as program, hunk and offset. how: cli, wb or proc; from: the
 * volume; seconds since amigentd first saw it, early 1 when it ran already at
 * amigentd's first look. Without t only the "seen" table is brought up to date. */
static void t_hunks(struct text *t, struct tasks_now *now)
{
    struct prog pg;
    ULONG ms = now_ms();
    LONG i, k;

    if (!seen_first)
        seen_first = ms ? ms : 1;
    seen_pass++;
    for (i = 1; i < now->count; i++) {  /* not the caller */
        struct Node *n = (struct Node *)now->at[i];
        BPTR seg;
        LONG hunk, at = -1;

        if (n->ln_Type != NT_PROCESS)
            continue;
        prog_of((struct Process *)n, &pg);
        for (seg = pg.seg, hunk = 0; seg && hunk < 64; hunk++) {
            ULONG *p = BADDR(seg);

            /* a hunk is a size long, a link and the code; anything else is not a seglist */
            if (((ULONG)p & 3) || !TypeOfMem(p - 1) || p[-1] < 8 || p[-1] > 0x1000000UL ||
                !TypeOfMem((UBYTE *)p + p[-1] - 5))
                break;
            if (at < 0)
                at = seen_mark((struct Task *)n, pg.seg, ms);
            if (!t)
                break;
            t_chr(t, 'H');
            t_tab(t);
            t_str(t, (const UBYTE *)(n->ln_Name ? n->ln_Name : "?"), FALSE);
            t_tab(t);
            t_str(t, (const UBYTE *)pg.cmd, FALSE);
            t_tab(t);
            t_num(t, hunk);
            t_tab(t);
            t_hex(t, (ULONG)(p + 1));
            t_tab(t);
            t_num(t, p[-1] - 8);  /* the size long counts itself and the link */
            t_tab(t);
            t_str(t, (const UBYTE *)pg.how, FALSE);
            t_tab(t);
            t_hex(t, (ULONG)n);
            t_tab(t);
            t_str(t, (const UBYTE *)pg.from, FALSE);
            t_tab(t);
            t_num(t, (ms - prog_seen[at].first) / 1000);
            t_tab(t);
            t_num(t, prog_seen[at].first == seen_first);
            t_chr(t, '\n');
            seg = *p;
        }
    }
    for (k = 0; k < SEEN_MAX; k++)  /* gone */
        if (prog_seen[k].task && prog_seen[k].pass != seen_pass)
            prog_seen[k].task = NULL;
}

/* M  name  version  start  end: resident modules, from ROM and from disk */
static void t_residents(struct text *t)
{
    ULONG *rm = (ULONG *)SysBase->ResModules;
    LONG guard = 0;

    while (rm && *rm && guard++ < 1024) {
        struct Resident *r;

        if (*rm & 0x80000000UL) {  /* a link to the next table */
            rm = (ULONG *)(*rm & 0x7FFFFFFFUL);
            continue;
        }
        r = (struct Resident *)*rm++;
        t_chr(t, 'M');
        t_tab(t);
        t_str(t, (const UBYTE *)(r->rt_Name ? r->rt_Name : "?"), FALSE);
        t_tab(t);
        t_num(t, r->rt_Version);
        t_tab(t);
        t_hex(t, (ULONG)r);
        t_tab(t);
        t_hex(t, (ULONG)r->rt_EndSkip);
        t_chr(t, '\n');
    }
}

static BOOL c_loaded(struct link *l)
{
    struct text t = {0};
    struct tasks_now *now;

    Forbid();
    if (!(now = tasks_now())) {
        Permit();
        return c_fault(l, ERROR_NO_FREE_STORE);
    }
    t_libs(&t, 'L', &SysBase->LibList);
    t_libs(&t, 'D', &SysBase->DeviceList);
    t_libs(&t, 'R', &SysBase->ResourceList);
    t_hunks(&t, now);
    t_residents(&t);
    Permit();
    FreeVec(now);
    return c_text(l, &t);
}

#define PEEK_MAX 65536

/* Only RAM that exec manages, and the Kickstart ROM: custom chips, CIAs and
 * expansion boards can change state or hang the bus when read. */
static BOOL peek_allowed(ULONG at, ULONG n)
{
    ULONG end = at + n - 1;
    struct MemHeader *mh;
    BOOL ok = FALSE;

    if (!n || n > PEEK_MAX || end < at)
        return FALSE;
#ifdef AMIGENT_APOLLO
    /* A MemHeader that covered a SAGA, PIP, VREG or ARNE window would still
     * be a read or write with side effects. Those windows are refused first. */
    if (apollo_mmio_hit(at, n))
        return FALSE;
#endif
    /* Kickstart ROM and the vectors below exec's list exist on classic
     * Amigas only: on AmigaOS 4 both are unmapped, and a read there is a DSI. */
    if (at >= 0xF80000UL && end <= 0xFFFFFFUL && !os4_here())
        return TRUE;
    if (end < 0x400 && !os4_here())  /* vectors and ExecBase at 4: chip RAM below exec's list */
        return TRUE;
    Forbid();
    for (mh = (struct MemHeader *)SysBase->MemList.lh_Head; mh->mh_Node.ln_Succ;
         mh = (struct MemHeader *)mh->mh_Node.ln_Succ)
        if (at >= (ULONG)mh->mh_Lower && end < (ULONG)mh->mh_Upper) {
            ok = TRUE;
            break;
        }
    Permit();
#ifdef __amigaos4__
    if (ok && !os4_readable(at, n))  /* inside a MemHeader, but not mapped */
        ok = FALSE;
#endif
    return ok;
}

/* The address comes as hex text in the name, the length in w:h. */
static BOOL c_peek(struct link *l, UWORD len, ULONG n)
{
    struct text t = {0};
    BOOL alive;
    char *hex = c_name(l, len, &alive), *p;
    ULONG at = 0;

    if (!hex)
        return alive ? c_fault(l, ERROR_NO_FREE_STORE) : FALSE;
    for (p = hex; *p; p++)
        at = at << 4 | (*p <= '9' ? *p - '0' : (*p | 0x20) - 'a' + 10);
    FreeVec(hex);
    if (!peek_allowed(at, n))
        return c_fail(l, 1, "only RAM exec manages and the Kickstart ROM, at most 64 KB");
    t_add(&t, (const void *)at, n);
    return c_text(l, &t);
}

/* The hex address in a request's name; FALSE when the link broke. */
static BOOL c_address(struct link *l, UWORD len, ULONG *at, BOOL *alive)
{
    char *hex = c_name(l, len, alive), *p;

    *at = 0;
    if (!hex)
        return FALSE;
    for (p = hex; *p; p++)
        *at = *at << 4 | (*p <= '9' ? *p - '0' : (*p | 0x20) - 'a' + 10);
    FreeVec(hex);
    return TRUE;
}

/* ---- tasks: what runs, at which priority, with how much stack ---------- */

/* T  address  name  command  type  pri  state  stack_size  stack_used  sig_wait  sig_recvd */
static void t_task(struct text *t, struct Task *task, const char *state)
{
    const UBYTE *cmd = NULL;
    ULONG size = (ULONG)task->tc_SPUpper - (ULONG)task->tc_SPLower;
    ULONG used = task == SysBase->ThisTask ? 0 : (ULONG)task->tc_SPUpper - (ULONG)task->tc_SPReg;

    if (task->tc_Node.ln_Type == NT_PROCESS)
        cmd = cli_command((struct Process *)task);
    t_chr(t, 'T');
    t_tab(t);
    t_hex(t, (ULONG)task);
    t_tab(t);
    t_str(t, (const UBYTE *)(task->tc_Node.ln_Name ? task->tc_Node.ln_Name : "?"), FALSE);
    t_tab(t);
    if (cmd && cmd[0]) {
        LONG k;
        for (k = 1; k <= cmd[0]; k++)
            t_chr(t, cmd[k] == '\t' || cmd[k] < ' ' ? ' ' : cmd[k]);
    }
    t_tab(t);
    t_str(t, (const UBYTE *)(task->tc_Node.ln_Type == NT_PROCESS ? "process" : "task"), FALSE);
    t_tab(t);
    t_num(t, task->tc_Node.ln_Pri);
    t_tab(t);
    t_str(t, (const UBYTE *)state, FALSE);
    t_tab(t);
    t_num(t, size);
    t_tab(t);
    t_num(t, used > size ? 0 : used);
    t_tab(t);
    t_hex(t, task->tc_SigWait);
    t_tab(t);
    t_hex(t, task->tc_SigRecvd);
    t_chr(t, '\n');
}

static BOOL c_tasks(struct link *l)
{
    struct text t = {0};
    struct tasks_now *now;
    LONG i;

    Forbid();
    if (!(now = tasks_now())) {
        Permit();
        return c_fault(l, ERROR_NO_FREE_STORE);
    }
    for (i = 0; i < now->count; i++)
        t_task(&t, now->at[i], i == 0 ? "run" : i < now->ready ? "ready" : "wait");
    Permit();
    FreeVec(now);
    return c_text(l, &t);
}

/* A task by address, only if it is one; call under Forbid. */
static struct Task *real_task(ULONG at)
{
    struct tasks_now *now = tasks_now();
    struct Task *task = NULL;
    LONG i;

    for (i = 0; now && i < now->count && !task; i++)
        if ((ULONG)now->at[i] == at)
            task = now->at[i];
    FreeVec(now);
    return task;
}

/* arg 1: priority y (-128..127); arg 2: break signals y (1 C, 2 D, 4 E, 8 F) */
static BOOL c_taskctl(struct link *l, UBYTE op, UWORD len, UWORD y)
{
    struct Task *task;
    BOOL alive;
    ULONG at;

    if (!c_address(l, len, &at, &alive))
        return alive ? c_fault(l, ERROR_NO_FREE_STORE) : FALSE;
    Forbid();
    task = real_task(at);
    if (task && op == 1)
        SetTaskPri(task, (BYTE)(WORD)y);
    else if (task && op == 2)
        Signal(task, (ULONG)(y & 15) << 12);  /* SIGBREAKB_CTRL_C is 12 */
    Permit();
    if (!task)
        return c_fail(l, 1, "no task at that address");
    return op == 1 || op == 2 ? c_ok(l) : c_fail(l, 1, "unknown task operation");
}

/* ---- what hangs: file systems, file work, channels (STUCK, 1.7.0) ------ */

/* Every handler (a DOS device with a process) and the first request waiting in
 * its port: a request that stays first for long means the handler took no new
 * work meanwhile. Brought up to date by the flight recorder, STUCK and SYSINFO. */
#define HS_MAX 24
static struct hstate {
    struct MsgPort *port;
    struct Message *head;  /* the first waiting request when last looked */
    ULONG since;           /* now_ms() since it is first */
    UBYTE seen;
    char name[24];
} hs[HS_MAX];

static void handler_scan(void)
{
    struct DosList *dl = AttemptLockDosList(LDF_DEVICES | LDF_READ);
    ULONG now = now_ms();
    LONG k;

    if ((ULONG)dl <= 1)  /* busy (V36-39 say 1 for that): next time */
        return;
    Forbid();
    for (k = 0; k < HS_MAX; k++)
        hs[k].seen = 0;
    while ((dl = NextDosEntry(dl, LDF_DEVICES))) {
        struct MsgPort *port = dl->dol_Task;
        struct Message *head;
        UBYTE *name = BADDR(dl->dol_Name);
        LONG free = -1;

        if (!port || !ram_ok((ULONG)port, sizeof(*port)))
            continue;
        for (k = 0; k < HS_MAX && hs[k].port != port; k++)
            if (!hs[k].port && free < 0)
                free = k;
        if (k == HS_MAX) {
            if (free < 0)
                continue;
            k = free;
            hs[k].port = port;
            hs[k].head = NULL;
            hs[k].since = now;
            hs[k].name[0] = 0;
            if (name && ram_ok((ULONG)name, 1))
                copy_name(hs[k].name, sizeof(hs[k].name), name + 1, name[0]);
        }
        hs[k].seen = 1;
        head = (struct Message *)port->mp_MsgList.lh_Head;
        if (!head->mn_Node.ln_Succ)
            head = NULL;
        if (head != hs[k].head) {
            hs[k].head = head;
            hs[k].since = now;
        }
    }
    for (k = 0; k < HS_MAX; k++)
        if (!hs[k].seen)
            hs[k].port = NULL;
    Permit();
    UnLockDosList(LDF_DEVICES | LDF_READ);
}

/* How long handler k has left its first request alone, 0 when none waits. */
static ULONG hs_stuck_ms(LONG k, ULONG now)
{
    /* since can be newer than now: handler_scan() ran after now was read */
    return hs[k].port && hs[k].head && (LONG)(now - hs[k].since) > 0 ? now - hs[k].since : 0;
}

#define HS_STUCK_MS 15000  /* a request untouched this long: the handler hangs */

/* SYSINFO's hung=: hung file calls and handlers; the oldest one into what. */
static LONG hung_now(char *what, LONG size, ULONG *secs)
{
    struct dproxy *p;
    ULONG now = now_ms(), age;
    LONG n = 0, k;

    handler_scan();
    what[0] = 0;
    *secs = 0;
    Forbid();
    for (p = proxies; p; p = p->next)
        if (p->orphan && p->busy) {
            n++;
            if ((age = now - p->since) / 1000 >= *secs) {
                *secs = age / 1000;
                strncpy(what, p->what, size - 1);
                what[size - 1] = 0;
            }
        }
    for (k = 0; k < HS_MAX; k++)
        if ((age = hs_stuck_ms(k, now)) >= HS_STUCK_MS) {
            n++;
            if (age / 1000 > *secs) {
                *secs = age / 1000;
                strcpy(what, "handler ");
                strncat(what, hs[k].name, size - 10);
            }
        }
    Permit();
    return n;
}

static void t_taskname(struct text *t, struct Task *task)
{
    if (!task || !ram_ok((ULONG)task, sizeof(*task)))
        t_chr(t, '-');
    else
        t_str(t, (const UBYTE *)(task->tc_Node.ln_Name ? task->tc_Node.ln_Name : "?"), FALSE);
}

/* N  now_ms  file_wait  hung  channels_busy  spare_in_use
 * C  slot  busy  busy_ms  command  spare
 * F  slot  busy|hung  ms  helper  what
 * H  device  port  task  task_name  run|ready|wait|?  pri  sig_wait  queued  stuck_ms
 * P  device  packet  type  arg1  arg2  arg3  waiter  waiter_name */
static BOOL c_stuck(struct link *l)
{
    struct text t = {0};
    struct dproxy *p;
    char what[64];
    ULONG now, secs;
    LONG k, n, busy = 0;

    mon_say('C', "what hangs", NULL);
    n = hung_now(what, sizeof(what), &secs);
    now = now_ms();
    Forbid();
    for (k = 0; k < CHANNEL_SLOTS; k++)
        if (chans[k].proc && chans[k].busy)
            busy++;
    t_chr(&t, 'N');
    t_tab(&t);
    t_num(&t, now);
    t_tab(&t);
    t_num(&t, file_wait);
    t_tab(&t);
    t_num(&t, n);
    t_tab(&t);
    t_num(&t, busy);
    t_tab(&t);
    t_num(&t, chans[CHANNELS].proc != NULL);
    t_chr(&t, '\n');
    for (k = 0; k < CHANNEL_SLOTS; k++) {
        struct channel *c = &chans[k];
        if (!c->proc)
            continue;
        t_chr(&t, 'C');
        t_tab(&t);
        t_num(&t, k);
        t_tab(&t);
        t_num(&t, c->busy);
        t_tab(&t);
        t_num(&t, c->busy ? now - c->started : 0);
        t_tab(&t);
        t_num(&t, c->cmd);
        t_tab(&t);
        t_num(&t, c->reserve);
        t_chr(&t, '\n');
    }
    for (p = proxies; p; p = p->next) {
        if (!p->busy)
            continue;
        t_chr(&t, 'F');
        t_tab(&t);
        t_num(&t, p->slot);
        t_tab(&t);
        t_str(&t, (const UBYTE *)(p->orphan ? "hung" : "busy"), FALSE);
        t_tab(&t);
        t_num(&t, now - p->since);
        t_tab(&t);
        t_hex(&t, (ULONG)p->proc);
        t_tab(&t);
        t_str(&t, (const UBYTE *)p->what, FALSE);
        t_chr(&t, '\n');
    }
    for (k = 0; k < HS_MAX; k++) {
        struct MsgPort *port = hs[k].port;
        struct Task *task;
        struct Node *m;
        LONG queued = 0, shown = 0;

        if (!port)
            continue;
        task = port->mp_SigTask;
        for (m = port->mp_MsgList.lh_Head; m->ln_Succ && queued < 1000; m = m->ln_Succ)
            queued++;
        t_chr(&t, 'H');
        t_tab(&t);
        t_str(&t, (const UBYTE *)hs[k].name, FALSE);
        t_tab(&t);
        t_hex(&t, (ULONG)port);
        t_tab(&t);
        t_hex(&t, (ULONG)task);
        t_tab(&t);
        t_taskname(&t, task);
        t_tab(&t);
        if (task && ram_ok((ULONG)task, sizeof(*task))) {
            t_str(&t, (const UBYTE *)(task->tc_State == TS_RUN ? "run" : task->tc_State == TS_READY ? "ready" :
                                      task->tc_State == TS_WAIT ? "wait" : "?"), FALSE);
            t_tab(&t);
            t_num(&t, task->tc_Node.ln_Pri);
            t_tab(&t);
            t_hex(&t, task->tc_SigWait);
        } else {
            t_chr(&t, '?');  /* t_str would turn tabs into spaces */
            t_tab(&t);
            t_chr(&t, '0');
            t_tab(&t);
            t_hex(&t, 0);
        }
        t_tab(&t);
        t_num(&t, queued);
        t_tab(&t);
        t_num(&t, hs_stuck_ms(k, now));
        t_chr(&t, '\n');
        for (m = port->mp_MsgList.lh_Head; m->ln_Succ && shown < 8; m = m->ln_Succ, shown++) {
            struct DosPacket *pk = (struct DosPacket *)m->ln_Name;
            struct Task *who = NULL;

            if (!ram_ok((ULONG)pk, sizeof(*pk)) || pk->dp_Link != (struct Message *)m)
                continue;  /* not a DOS packet */
            if (pk->dp_Port && ram_ok((ULONG)pk->dp_Port, sizeof(struct MsgPort)))
                who = pk->dp_Port->mp_SigTask;
            t_chr(&t, 'P');
            t_tab(&t);
            t_str(&t, (const UBYTE *)hs[k].name, FALSE);
            t_tab(&t);
            t_hex(&t, (ULONG)pk);
            t_tab(&t);
            t_num(&t, pk->dp_Type);
            t_tab(&t);
            t_hex(&t, pk->dp_Arg1);
            t_tab(&t);
            t_hex(&t, pk->dp_Arg2);
            t_tab(&t);
            t_hex(&t, pk->dp_Arg3);
            t_tab(&t);
            t_hex(&t, (ULONG)who);
            t_tab(&t);
            t_taskname(&t, who);
            t_chr(&t, '\n');
        }
    }
    Permit();
    return c_text(l, &t);
}

/* ---- flight recorder (FLIGHT, 1.7.0) ------------------------------------ */

/* A process at priority 30 wakes every tick (100 ms, 200 on a 68000/010; 20
 * after something odd) and notes which task heads TaskReady (it ran) and which
 * others are in it (they wanted to). Every window (FLIGHT seconds, 2 after
 * something odd) becomes a snapshot in a ring in memory. A copy of the ring
 * goes to FLIGHTFILE every FLIGHTSAVE minutes and after something odd (at most
 * once a minute), written by a process of its own so a hung disk never stops
 * the sampling; the copy from before amigentd started is read back at the start. */
static char *fl_before;      /* the saved copy from before, as text */
static ULONG fl_before_len;
static volatile ULONG fl_requests;
static char fl_last[40];
static volatile UBYTE fl_fine_now;
static ULONG fl_tick;
static struct Task *volatile fl_disk_task;  /* a load or save runs */

static void flight_note(const char *what, const char *arg)
{
    LONG n;

    if (!fl_ring)
        return;
    Forbid();
    fl_requests++;
    copy_name(fl_last, sizeof(fl_last), (const UBYTE *)what, 39);
    n = strlen(fl_last);
    if (arg && n < (LONG)sizeof(fl_last) - 2) {
        fl_last[n++] = ' ';
        copy_name(fl_last + n, sizeof(fl_last) - n, (const UBYTE *)arg, 39);
    }
    Permit();
}

static void fl_lines(struct text *t, const struct fl_snap *s)
{
    LONG i;

    t_chr(t, 'S');
    t_tab(t); t_num(t, s->seq);
    t_tab(t); t_num(t, s->ms);
    t_tab(t); t_num(t, s->clock);
    t_tab(t); t_num(t, s->flags);
    t_tab(t); t_num(t, s->samples);
    t_tab(t); t_num(t, s->tick);
    t_tab(t); t_num(t, s->idle);
    t_tab(t); t_num(t, s->gap);
    t_tab(t); t_num(t, s->chip);
    t_tab(t); t_num(t, s->fast);
    t_tab(t); t_num(t, s->largest);
    t_tab(t); t_num(t, s->requests);
    t_tab(t); t_str(t, (const UBYTE *)s->front, FALSE);
    t_tab(t); t_str(t, (const UBYTE *)s->active, FALSE);
    t_tab(t); t_str(t, (const UBYTE *)s->last, FALSE);
    t_tab(t); t_str(t, (const UBYTE *)s->devices, FALSE);
    t_tab(t); t_str(t, (const UBYTE *)s->stuck, FALSE);
    t_chr(t, '\n');
    for (i = 0; i < s->ntasks; i++) {
        const struct fl_task *k = &s->tasks[i];
        t_chr(t, 'T');
        t_tab(t); t_num(t, s->seq);
        t_tab(t); t_hex(t, k->task);
        t_tab(t); t_num(t, k->pri);
        t_tab(t); t_num(t, k->got);
        t_tab(t); t_num(t, k->wanted);
        t_tab(t); t_chr(t, k->state);
        t_tab(t); t_hex(t, k->sigwait);
        t_tab(t); t_str(t, (const UBYTE *)k->name, FALSE);
        t_chr(t, '\n');
    }
}

/* A copy of the ring, taken under Forbid; NULL without memory. */
static struct fl_ring *fl_copy(void)
{
    struct fl_ring *r = fl_ring ? AllocVec(sizeof(*r), MEMF_ANY) : NULL;

    if (r) {
        Forbid();
        CopyMem(fl_ring, r, sizeof(*r));
        Permit();
    }
    return r;
}

static ULONG clock_now(void)
{
    struct DateStamp ds;

    DateStamp(&ds);
    return (ULONG)ds.ds_Days * 86400 + ds.ds_Minute * 60 + ds.ds_Tick / TICKS_PER_SECOND;
}

struct fl_job {
    BOOL load;
    char *text;
    ULONG len;
};

static void AMIGENT_SAVEDS fl_disk_main(void)
{
    struct fl_job *job;
    BPTR fh;
    char tmp[136];

    Wait(SIGBREAKF_CTRL_F);
    job = FindTask(NULL)->tc_UserData;
    if (job->load) {
        UBYTE *buf = AllocVec(16384, MEMF_ANY);
        LONG n = 0;

        if (buf && (fh = Open(flight_file, MODE_OLDFILE))) {
            n = Read(fh, buf, 16384);
            Close(fh);
        }
        if (buf && n > 0) {
            while (n > 0 && buf[n - 1] != '\n')  /* only whole lines */
                n--;
            Forbid();
            fl_before = (char *)buf;
            fl_before_len = n;
            Permit();
        } else
            FreeVec(buf);
    } else {
        strcpy(tmp, flight_file);
        strcat(tmp, ".new");
        if ((fh = Open(tmp, MODE_NEWFILE))) {
            LONG ok = Write(fh, job->text, job->len) == (LONG)job->len;
            Close(fh);
            if (ok) {
                DeleteFile(flight_file);
                Rename(tmp, flight_file);
            } else
                DeleteFile(tmp);
        }
    }
    FreeVec(job->text);
    FreeVec(job);
    Forbid();
    fl_disk_task = NULL;
    children--;
    Signal(server, 1UL << chan_gone);
}

/* Starts a load of the saved copy, or a save of the ring; FALSE when one runs still. */
static BOOL fl_disk(BOOL load)
{
    struct fl_job *job = AllocVec(sizeof(*job), MEMF_CLEAR);
    struct Process *proc;

    if (!job || fl_disk_task || !flight_file[0]) {
        FreeVec(job);
        return FALSE;
    }
    job->load = load;
    if (!load) {
        struct fl_ring *r = fl_copy();
        struct text t = {0};
        LONG i;

        if (r) {
            t_chr(&t, 'R');
            t_tab(&t);
            t_num(&t, clock_now());
            t_tab(&t);
            t_num(&t, now_ms() - start_ms);
            t_chr(&t, '\n');
            for (i = 0; i < r->count; i++)
                fl_lines(&t, fl_at(r, i));
            FreeVec(r);
        }
        if (!r || t.broke) {
            FreeVec(t.buf);
            FreeVec(job);
            return FALSE;
        }
        job->text = (char *)t.buf;
        job->len = t.len;
    }
    Forbid();
    children++;
    Permit();
    proc = CreateNewProcTags(NP_Entry, (ULONG)fl_disk_main, NP_Name, (ULONG)"amigentd flight file",
                             NP_StackSize, 8192, NP_Priority, 0, NP_WindowPtr, -1, TAG_END);
    if (!proc) {
        Forbid();
        children--;
        Permit();
        FreeVec(job->text);
        FreeVec(job);
        return FALSE;
    }
    fl_disk_task = &proc->pr_Task;
    proc->pr_Task.tc_UserData = job;
    Signal(&proc->pr_Task, SIGBREAKF_CTRL_F);
    return TRUE;
}

/* The end of a window: who of them is still there, what the screen shows, memory,
 * handlers; judged and put into the ring. */
static UWORD fl_window(struct fl_slot *slot, LONG used, UWORD samples, UWORD idle, ULONG gap,
                       ULONG *free_before, BOOL first, ULONG requests)
{
    struct tasks_now *now;
    struct fl_snap *s, snap;
    struct Node *n;
    ULONG ms = now_ms(), age;
    UWORD flags;
    LONG i, k, d = 0;

    memset(&snap, 0, sizeof(snap));
    Forbid();
    if ((now = tasks_now())) {
        for (k = 0; k < used; k++) {
            slot[k].state = 'g';
            for (i = 0; i < now->count; i++)
                if ((ULONG)now->at[i] == slot[k].task) {
                    struct Task *task = now->at[i];
                    slot[k].state = i < now->ready ? 'r' : 'w';
                    slot[k].sigwait = task->tc_SigWait;
                    slot[k].pri = task->tc_Node.ln_Pri;
                    break;
                }
        }
        t_hunks(NULL, now);  /* "since when" for LOADED */
    }
    if (IntuitionBase->FirstScreen)
        copy_name(snap.front, sizeof(snap.front), IntuitionBase->FirstScreen->Title, 23);
    if (IntuitionBase->ActiveWindow)
        copy_name(snap.active, sizeof(snap.active), IntuitionBase->ActiveWindow->Title, 23);
    for (n = SysBase->DeviceList.lh_Head; n->ln_Succ; n = n->ln_Succ) {
        struct Library *lib = (struct Library *)n;
        char part[40];
        LONG len, j;

        if (!lib->lib_OpenCnt || !n->ln_Name)
            continue;
        copy_name(part, 28, (const UBYTE *)n->ln_Name, 27);
        for (j = 0; part[j] && part[j] != '.'; j++)
            ;
        part[j++] = ' ';
        dec(part + j, lib->lib_OpenCnt);
        len = strlen(part);
        if (d + len + 2 >= (LONG)sizeof(snap.devices))
            break;
        if (d)
            snap.devices[d++] = ',';
        strcpy(snap.devices + d, part);
        d += len;
    }
    strcpy(snap.last, fl_last);
    Permit();
    FreeVec(now);
    snap.chip = AvailMem(MEMF_CHIP);
    snap.fast = AvailMem(MEMF_FAST);
    snap.largest = AvailMem(MEMF_ANY | MEMF_LARGEST);
    handler_scan();
    flags = fl_judge(slot, used, samples, idle, *free_before, snap.chip + snap.fast,
                     snap.tasks, &snap.ntasks);
    *free_before = snap.chip + snap.fast;
    Forbid();
    for (k = 0; k < HS_MAX; k++)
        if ((age = hs_stuck_ms(k, ms)) >= HS_STUCK_MS && !snap.stuck[0]) {
            flags |= FLF_STUCK;
            copy_name(snap.stuck, 28, (const UBYTE *)hs[k].name, 27);
            strcat(snap.stuck, " ");
            dec(snap.stuck + strlen(snap.stuck), age / 1000);
            strcat(snap.stuck, " s");
        }
    Permit();
    if (gap >= 1000)
        flags |= FLF_GAP;
    if (first)
        flags |= FLF_START;
    if (fl_fine_now)
        flags |= FLF_FINE;
    snap.ms = ms - start_ms;
    snap.clock = clock_now();
    snap.samples = samples;
    snap.idle = idle;
    snap.tick = fl_tick;
    snap.gap = gap > 65535 ? 65535 : gap;
    snap.requests = requests > 65535 ? 65535 : requests;
    snap.flags = flags;
    Forbid();
    s = fl_push(fl_ring);
    snap.seq = s->seq;
    CopyMem(&snap, s, sizeof(snap));
    Permit();
    return flags;
}

static void AMIGENT_SAVEDS flight_main(void)
{
    struct MsgPort *port = CreateMsgPort();
    struct timerequest *tr = port ? (struct timerequest *)CreateIORequest(port, sizeof(*tr)) : NULL;
    struct fl_slot *slot = AllocVec(sizeof(*slot) * FL_SLOTS, MEMF_ANY | MEMF_CLEAR);
    ULONG base = SysBase->AttnFlags & AFF_68020 ? 100 : 200, free_before = 0, saved = now_ms();
    ULONG req0 = 0;
    LONG calm = 0, loaded = 0;
    BOOL quit = FALSE, first = TRUE, opened = FALSE;

    Wait(SIGBREAKF_CTRL_F);
    if (tr && slot && !OpenDevice((CONST_STRPTR)TIMERNAME, UNIT_MICROHZ, (struct IORequest *)tr, 0))
        opened = TRUE;
    if (opened && !fl_before)  /* kept across a warm restart: newer than the file */
        fl_disk(TRUE);
    while (opened && !quit) {
        ULONG start = now_ms(), last = start, window, gap = 0, late;
        UWORD samples = 0, idle = 0;
        LONG used = 0;
        UWORD flags;

        fl_fine_now = calm > 0;
        fl_tick = fl_fine_now ? 20 : base;
        window = fl_fine_now ? 2000 : flight_secs * 1000;
        for (;;) {
            struct Node *n;
            ULONG t;
            LONG k;

            tr->tr_node.io_Command = TR_ADDREQUEST;
            tr->tr_time.tv_secs = 0;
            tr->tr_time.tv_micro = fl_tick * 1000;
            SendIO((struct IORequest *)tr);
            if (Wait((1UL << port->mp_SigBit) | SIGBREAKF_CTRL_C) & SIGBREAKF_CTRL_C) {
                quit = TRUE;
                if (!CheckIO((struct IORequest *)tr))
                    AbortIO((struct IORequest *)tr);
                WaitIO((struct IORequest *)tr);
                break;
            }
            WaitIO((struct IORequest *)tr);
            t = now_ms();
            late = t - last;
            late = late > fl_tick ? late - fl_tick : 0;
            if (late > gap)
                gap = late;
            last = t;
            Forbid();
            n = SysBase->TaskReady.lh_Head;
            if (!n->ln_Succ)
                idle++;
            for (; n->ln_Succ; n = n->ln_Succ) {
                k = fl_slot(slot, &used, (ULONG)n);
                if (k < 0)
                    continue;
                if (!slot[k].name[0]) {
                    copy_name(slot[k].name, FL_NAME, (const UBYTE *)(n->ln_Name ? n->ln_Name : "?"), FL_NAME - 1);
                    slot[k].pri = n->ln_Pri;
                }
                if (n == SysBase->TaskReady.lh_Head)
                    slot[k].got++;
                slot[k].wanted++;
            }
            Permit();
            if (samples < 65535)
                samples++;
            if (t - start >= window)
                break;
        }
        if (quit)
            break;
        {
            ULONG req = fl_requests;
            flags = fl_window(slot, used, samples, idle, gap, &free_before, first, req - req0);
            req0 = req;
        }
        first = FALSE;
        fl_fine(flags, &calm, &loaded);
        if ((flight_save && now_ms() - saved >= flight_save * 60000UL) ||
            ((flags & ~(FLF_FINE | FLF_START)) && now_ms() - saved >= 60000UL)) {
            if (fl_disk(FALSE))
                saved = now_ms();
        }
    }
    if (opened)
        CloseDevice((struct IORequest *)tr);
    if (tr)
        DeleteIORequest((struct IORequest *)tr);
    if (port)
        DeleteMsgPort(port);
    FreeVec(slot);
    Forbid();
    flight_task = NULL;
    children--;
    Signal(server, 1UL << chan_gone);
}

/* X  now_ms  clock  seconds  tick  fine  seq  file  save_minutes
 * B  line  (the saved copy from before, when since is 0)
 * S  seq  ms  clock  flags  samples  tick  idle  gap  chip  fast  largest  requests
 *    front  active  last_request  devices  stuck
 * T  seq  task  pri  got  wanted  state  sig_wait  name
 * since: only snapshots after that number. */
static BOOL c_flight(struct link *l, ULONG since)
{
    struct text t = {0};
    struct fl_ring *r = fl_copy();
    ULONG at;
    LONG i;

    mon_say('C', "flight recorder", NULL);
    t_chr(&t, 'X');
    t_tab(&t); t_num(&t, now_ms() - start_ms);
    t_tab(&t); t_num(&t, clock_now());
    t_tab(&t); t_num(&t, fl_ring ? flight_secs : 0);
    t_tab(&t); t_num(&t, fl_tick);
    t_tab(&t); t_num(&t, fl_fine_now);
    t_tab(&t); t_num(&t, r ? r->seq : 0);
    t_tab(&t); t_str(&t, (const UBYTE *)flight_file, FALSE);
    t_tab(&t); t_num(&t, flight_save);
    t_chr(&t, '\n');
    if (!since) {
        Forbid();  /* the copy from before stays as it is once read */
        for (at = 0; fl_before && at < fl_before_len;) {
            ULONG end = at;
            while (end < fl_before_len && fl_before[end] != '\n')
                end++;
            t_add(&t, "B\t", 2);
            t_add(&t, fl_before + at, end - at);
            t_chr(&t, '\n');
            at = end + 1;
        }
        Permit();
    }
    for (i = 0; r && i < r->count; i++)
        if (fl_at(r, i)->seq > since)
            fl_lines(&t, fl_at(r, i));
    FreeVec(r);
    return c_text(l, &t);
}

/* ---- poke: only when amigentd was started with ALLOWPOKE --------------- */

static void flush_caches(void);

/* The whole POKE payload gets IO_SECONDS plus a second for every POKE_RATE
 * bytes: 64 KB at 256 bytes a second still arrives, within 286 s. */
#define POKE_RATE 256UL

static ULONG poke_budget_ms(ULONG n)
{
    if (n > PEEK_MAX)
        n = PEEK_MAX;  /* n * 1000 stays far below 2^32 */
    return IO_SECONDS * 1000UL + n * 1000UL / POKE_RATE;
}

/* Length uses the same PEEK_MAX bound as PEEK. Order: address -> size ->
 * ALLOWPOKE -> region -> receive -> write. A huge n must not allocate or
 * hang the receive before ALLOWPOKE is checked. The payload must keep
 * coming (IO_SECONDS between fragments) and be complete within
 * poke_budget_ms(n). */
static BOOL c_poke(struct link *l, UWORD len, ULONG n)
{
    BOOL alive;
    ULONG at, deadline;
    UBYTE *data;

    if (!c_address(l, len, &at, &alive))
        return alive ? c_fault(l, ERROR_NO_FREE_STORE) : FALSE;
    if (!n)
        return c_fail(l, 1, "only RAM exec manages, at most 64 KB");
    if (n > PEEK_MAX)
        return FALSE;  /* close: do not drain an unbounded declared payload */
    deadline = now_ms() + poke_budget_ms(n);
    if (!allow_poke)
        return l_skip_until(l, n, deadline) &&
               c_fail(l, 1, "writing memory is off; start amigentd with ALLOWPOKE to allow it");
#ifdef AMIGENT_APOLLO
    /* APoke is not this command. The same RAM gate applies, and a window
     * whose read has a side effect is not a place to write either. */
    if (apollo_mmio_hit(at, n))
        return l_skip_until(l, n, deadline) &&
               c_fail(l, 1, "that range includes Apollo registers that a read can change");
#endif
    if (!peek_allowed(at, n) || (at >= 0xF80000UL && !os4_here()))  /* the ROM; OS4 RAM is all up there */
        return l_skip_until(l, n, deadline) &&
               c_fail(l, 1, "only RAM exec manages, at most 64 KB");
    if (!(data = AllocVec(n, MEMF_ANY)))
        return l_skip_until(l, n, deadline) && c_fault(l, ERROR_NO_FREE_STORE);
    if (!l_recv_until(l, data, n, deadline)) {
        FreeVec(data);
        return FALSE;  /* incomplete / deadline: close - do not treat as next command */
    }
    mon_say('C', "write memory", NULL);
    Disable();
    CopyMem(data, (APTR)at, n);
    Enable();
    CacheClearU();
    FreeVec(data);
    return c_ok(l);
}

/* ---- trace: tracepoints in a running program ----------------------------
 * A tracepoint puts TRAP #15 over one instruction of a program's code and
 * makes our trap handler (src/native/amiga/daemon/trapstub.s) that task's tc_TrapCode. When the
 * program gets there, the handler keeps the registers and a bit of the stack,
 * puts the instruction back and lets the program go on as if nothing
 * happened: it fires once, and the program never stops.
 *
 * The trap stub is the upstream 1.4.0 handler. Its behaviour on a 68080 has
 * not been validated on hardware. Apollo builds (AMIGENT_APOLLO) refuse TRACE
 * set before any code or trap-handler change; list and clear still work. */

static const UBYTE trap_code[68] = {
    0x0c, 0x97, 0x00, 0x00, 0x00, 0x2f, 0x66, 0x2a, 0x48, 0xe7, 0xff, 0xfe,
    0x4e, 0x68, 0x2f, 0x08, 0x48, 0x6f, 0x00, 0x04, 0x2e, 0x3a, 0x00, 0x22,
    0x67, 0x12, 0x28, 0x47, 0x4e, 0x94, 0x4a, 0x80, 0x67, 0x0a, 0x50, 0x8f,
    0x4c, 0xdf, 0x7f, 0xff, 0x58, 0x8f, 0x4e, 0x73, 0x50, 0x8f, 0x4c, 0xdf,
    0x7f, 0xff, 0x2f, 0x3a, 0x00, 0x08, 0x4e, 0x75, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x41, 0x4d, 0x54, 0x52};
#define TRAP_HOOK 56
#define TRAP_OLD 60
#define TRACES 8

struct trace {
    UWORD *at;
    UWORD orig;
    UBYTE armed, hit;
    struct Task *task;
    UBYTE *stub;
    ULONG regs[18];  /* d0-d7, a0-a7 (the user stack), SR, PC */
    ULONG stack[8];
    ULONG when;      /* the how manyth hit this was */
};

static struct trace traces[TRACES];
static ULONG trace_count;
static UBYTE cpu_cache;  /* 0 none, 1 68020/030, 2 68040/060 */

/* Clear the caches from supervisor mode, where CacheClearU() is no help. */
#if defined(__amigaos4__)
static inline void sv_flush030(void) {}  /* never called: TRACE is refused on OS4 */
static inline void sv_flush040(void) {}
#elif defined(__VBCC__)
void sv_flush030(void) = "\tdc.w\t$4e7a,$0002\n\tdc.w\t$0040,$0808\n\tdc.w\t$4e7b,$0002";
void sv_flush040(void) = "\tdc.w\t$f4f8";
#else
static inline void sv_flush030(void)
{
    __asm__ volatile(".word 0x4e7a,0x0002\n\t.word 0x0040,0x0808\n\t.word 0x4e7b,0x0002" : : : "d0", "cc");
}
static inline void sv_flush040(void)
{
    __asm__ volatile(".word 0xf4f8");
}
#endif

static void flush_caches(void)
{
    CacheClearU();
}

/* Called by the stub in supervisor mode: regs is d0-d7, a0-a6, the trap
 * number, then SR (word) and PC (long) of the exception frame. */
static LONG trace_hit(ULONG *regs, ULONG usp)
{
    UBYTE *frame = (UBYTE *)(regs + 16);
    ULONG pc = *(ULONG *)(frame + 2) - 2;
    LONG i, k;

    for (i = 0; i < TRACES; i++) {
        struct trace *tr = &traces[i];

        if (!tr->armed || (ULONG)tr->at != pc)
            continue;
        for (k = 0; k < 15; k++)
            tr->regs[k] = regs[k];
        tr->regs[15] = usp;
        tr->regs[16] = *(UWORD *)frame;
        tr->regs[17] = pc;
        for (k = 0; k < 8; k++)
            tr->stack[k] = ((ULONG *)usp)[k];
        *tr->at = tr->orig;
        if (cpu_cache == 2)
            sv_flush040();
        else if (cpu_cache == 1)
            sv_flush030();
        *(ULONG *)(frame + 2) = pc;
        tr->when = ++trace_count;  /* no timer here: supervisor mode */
        tr->armed = 0;
        tr->hit = 1;
        return 1;
    }
    return 0;  /* some other TRAP #15: the task's earlier trap code gets it */
}

/* The process whose code holds at, or NULL; call under Forbid. */
static struct Task *code_owner(ULONG at)
{
    struct tasks_now *now = tasks_now();
    struct Task *owner = NULL;
    LONG i;

    for (i = 1; now && i < now->count && !owner; i++) {
        struct Process *pr = (struct Process *)now->at[i];
        BPTR seg = 0;
        LONG hunk;

        if (pr->pr_Task.tc_Node.ln_Type != NT_PROCESS)
            continue;
        if (pr->pr_CLI && ram_ok((ULONG)BADDR(pr->pr_CLI), sizeof(struct CommandLineInterface)))
            seg = ((struct CommandLineInterface *)BADDR(pr->pr_CLI))->cli_Module;
#ifdef __amigaos4__
        if (!seg)
            seg = pr->pr_CurrentSeg;
#else
        if (!seg && pr->pr_SegList) {
            BPTR *array = BADDR(pr->pr_SegList);
            if (ram_ok((ULONG)array, 16) && array[0] >= 3 && array[0] < 16)
                seg = array[3];
        }
#endif
        for (hunk = 0; seg && hunk < 64; hunk++) {
            ULONG *p = BADDR(seg);

            if (((ULONG)p & 3) || !TypeOfMem(p - 1) || p[-1] < 8 || p[-1] > 0x1000000UL)
                break;
            if (at >= (ULONG)(p + 1) && at + 2 <= (ULONG)(p - 1) + p[-1]) {
                owner = (struct Task *)pr;
                break;
            }
            seg = *p;
        }
    }
    FreeVec(now);
    return owner;
}

static void trace_disarm(struct trace *tr)
{
    Disable();
    if (tr->armed) {
        if (*tr->at == 0x4E4F)  /* only our TRAP goes; the code may be gone or reused */
            *tr->at = tr->orig;
        tr->armed = 0;
    }
    Enable();
    CacheClearU();
}

/* Before amigentd goes: no TRAP #15 stays behind; the stubs stay, their hook
 * cleared, since a task keeps its tc_TrapCode. */
static void traces_off(void)
{
    LONG i;

    for (i = 0; i < TRACES; i++) {
        trace_disarm(&traces[i]);
        if (traces[i].stub)
            *(ULONG *)(traces[i].stub + TRAP_HOOK) = 0;
    }
    CacheClearU();
}

static void t_trace(struct text *t, LONG i)
{
    struct trace *tr = &traces[i];
    LONG k;

    t_str(t, (const UBYTE *)(tr->hit ? "HIT" : tr->armed ? "SET" : "OFF"), FALSE);
    t_tab(t);
    t_hex(t, (ULONG)tr->at);
    t_tab(t);
    t_hex(t, (ULONG)tr->task);
    if (tr->hit) {
        t_tab(t);
        t_num(t, tr->when);
        for (k = 0; k < 18; k++) {
            t_tab(t);
            t_hex(t, tr->regs[k]);
        }
        for (k = 0; k < 8; k++) {
            t_tab(t);
            t_hex(t, tr->stack[k]);
        }
    }
    t_chr(t, '\n');
}

/* arg 1: set at the address; 2: list; 3: clear all */
static BOOL c_trace(struct link *l, UBYTE op, UWORD len)
{
    struct text t = {0};
    struct trace *tr = NULL;
    struct Task *task;
    BOOL alive;
    ULONG at = 0;
    LONG i;

    if (len && !c_address(l, len, &at, &alive))
        return alive ? c_fault(l, ERROR_NO_FREE_STORE) : FALSE;
    if (op == 2) {
        for (i = 0; i < TRACES; i++)
            if (traces[i].at)
                t_trace(&t, i);
        return c_text(l, &t);
    }
    if (op == 3) {
        for (i = 0; i < TRACES; i++) {
            trace_disarm(&traces[i]);
            traces[i].at = NULL;
            traces[i].hit = 0;
        }
        return c_ok(l);
    }
    if (op != 1)
        return c_fail(l, 1, "unknown trace operation");
#ifdef AMIGENT_APOLLO
    /* 68080 trap stub not hardware-validated: refuse before patching code or tc_TrapCode. */
    (void)at;
    return c_fail(l, 1, "tracepoints are not supported on this Apollo build yet");
#endif
#ifdef __amigaos4__
    /* The trap stub is 68k code for a 68k tc_TrapCode. */
    (void)at;
    return c_fail(l, 1, "tracepoints are not supported on the AmigaOS 4 build yet");
#endif
    if (at & 1)
        return c_fail(l, 1, "code starts at an even address");
    for (i = 0; i < TRACES; i++)  /* a second one would take our TRAP for the instruction */
        if (traces[i].armed && (ULONG)traces[i].at == at)
            return c_fail(l, 1, "a tracepoint waits there already");
    for (i = 0; i < TRACES && !tr; i++)
        if (!traces[i].armed && !(traces[i].hit && traces[i].at))
            tr = &traces[i];
    if (!tr)
        return c_fail(l, 1, "all 8 tracepoints are in use; clear them first");
    Forbid();
    task = code_owner(at);
    Permit();
    if (!task)
        return c_fail(l, 1, "not in the code of a running program (see LOADED)");
    if (task == FindTask(NULL) || task == server)
        return c_fail(l, 1, "not in amigentd itself");
    if (!tr->stub || tr->task != task) {  /* one stub per task, it keeps the task's old trap code */
        LONG j;
        UBYTE *stub = NULL;
        for (j = 0; j < TRACES; j++)
            if (traces[j].stub && traces[j].task == task)
                stub = traces[j].stub;
        if (!stub) {
            if (!(stub = AllocMem(sizeof(trap_code), MEMF_PUBLIC)))
                return c_fault(l, ERROR_NO_FREE_STORE);
            CopyMem((APTR)trap_code, stub, sizeof(trap_code));
            *(ULONG *)(stub + TRAP_HOOK) = (ULONG)trace_hit;
            CacheClearU();
        }
        tr->stub = stub;
    }
    Forbid();
    if (!real_task((ULONG)task)) {
        Permit();
        return c_fail(l, 1, "the program ended meanwhile");
    }
    if (task->tc_TrapCode != (APTR)tr->stub) {
        *(ULONG *)(tr->stub + TRAP_OLD) = (ULONG)task->tc_TrapCode;
        task->tc_TrapCode = (APTR)tr->stub;
    }
    *(ULONG *)(tr->stub + TRAP_HOOK) = (ULONG)trace_hit;
    tr->task = task;
    tr->at = (UWORD *)at;
    tr->hit = 0;
    Disable();
    tr->orig = *tr->at;
    if (tr->orig == 0x4E4F) {  /* a TRAP #15 there already: not ours to take */
        Enable();
        Permit();
        return c_fail(l, 1, "there is a TRAP #15 there already");
    }
    *tr->at = 0x4E4F;  /* TRAP #15 */
    tr->armed = 1;
    Enable();
    Permit();
    CacheClearU();
    mon_say('C', "tracepoint set", NULL);
    return c_ok(l);
}

/* ---- probes: locks, CPU load, window dragging, a quiet monitor --------- */

/* The monitor stops drawing for secs seconds (0 again at once): its window
 * holds its layer while it draws, and Intuition waits for that. */
static void quiet_monitor(ULONG secs)
{
    char n[12];

    mon_quiet_until = secs ? now_ms() + secs * 1000 : 0;
    dec(n, secs);
    mon_say('Q', n, NULL);
}

/* ---- turns (1.8.0) ----------------------------------------------------- */

/* Several AI agents, a person at the remote desktop and the person at the
 * Amiga can share one Amiga. Looking is always free for everybody: pictures,
 * screen text, files read, task lists. Only what changes something (mouse,
 * keys, commands, writing files) asks whose turn it is:
 *
 * - A person always goes first. Input that comes from the Amiga's own mouse and
 *   keyboard, or from a remote desktop that said it is a person, holds the
 *   agents back for PRESENCE seconds after the last movement (turn_person).
 * - HANDS OFF (the hotkey, Exchange, ARexx) keeps every agent's hands off
 *   until it is lifted.
 * - An agent, or a script on the Amiga, can take a turn for some seconds.
 *   Meanwhile the others get status 3 and a text that says who has the Amiga,
 *   for how long and why, and their place in line. The line goes by priority,
 *   then by waiting time; a place is kept while its owner keeps asking. A
 *   higher priority may take a turn over, and the one it was taken from is told
 *   by whom and why on its next try.
 * With no turn taken, nobody in line, no hands off and no person moving, all
 * goes on as before 1.8.0. Plain C on purpose, under Forbid in the callers:
 * tests/test_turns_c.py builds this part for the PC. */
#ifndef TURN_NAME
#define TURN_NAME 40
#endif
#define TURN_WHY 60
#define TURN_LINE 8
#define TURN_LINE_MS 20000  /* a place in line, kept this long after the last try */
#define TURN_DEFAULT 300    /* seconds of a turn taken without a length */
#define TURN_MOST 3600      /* longest turn: a holder that died must not lock out the rest */
#define TURN_PERSON 100     /* a person's priority; agents and scripts get at most 99 */
#define TURN_WAIT 1         /* HANDS flags: wait in line */
#define TURN_OVER 2         /*              take over from a lower priority */
#define TURN_REFUSED 3      /* the status for "not your turn" */

struct turn_who {
    char name[TURN_NAME + 1];
    UBYTE kind;  /* 'A' agent, 'P' person, 'S' script on the Amiga, 0 unnamed */
    UBYTE prio;
    ULONG since;  /* holder: when the turn began; line: when the wait began */
    ULONG seen;   /* line: the last try */
};

static struct turn_who turn_holder;  /* name[0] == 0 and kind == 0: nobody */
static BOOL turn_held;
static ULONG turn_until;  /* when the turn ends */
static char turn_why[TURN_WHY + 1];
static struct turn_who turn_line[TURN_LINE];
static LONG turn_waiting;
static char turn_lost[TURN_NAME + 1], turn_lost_by[TURN_NAME + 1], turn_lost_why[TURN_WHY + 1];
static ULONG turn_lost_at;
static BOOL hands_off;          /* the person asked every agent to keep off */
static volatile ULONG person_ms;  /* the person's last own input, 0 never */
static ULONG presence_ms = 3000;  /* PRESENCE: how long that holds the agents back */

static void turn_copy(char *to, const char *from, LONG most)
{
    LONG i;

    for (i = 0; from && from[i] && i < most; i++)
        to[i] = from[i] == '\t' || from[i] == '\n' ? ' ' : from[i];
    to[i] = 0;
}

static BOOL turn_same(const char *a, const char *b)
{
    return strcmp(a, b) == 0;
}

/* Turns that ran out end; places in line nobody asked about for a while go. */
static void turn_expire(ULONG now)
{
    LONG i, j;

    if (turn_held && (LONG)(now - turn_until) >= 0)
        turn_held = FALSE;
    for (i = j = 0; i < turn_waiting; i++)
        if (now - turn_line[i].seen < TURN_LINE_MS)
            turn_line[j++] = turn_line[i];
    turn_waiting = j;
}

/* Who comes first: the higher priority, then who waits longer. */
static BOOL turn_before(const struct turn_who *a, const struct turn_who *b)
{
    return a->prio != b->prio ? a->prio > b->prio : (LONG)(b->since - a->since) > 0;
}

/* 1 for the first in line, 0 when name has no place. */
static LONG turn_place(const char *name)
{
    LONG i, k, place = 0;

    for (i = 0; i < turn_waiting; i++)
        if (turn_same(turn_line[i].name, name)) {
            for (place = 1, k = 0; k < turn_waiting; k++)
                if (k != i && turn_before(&turn_line[k], &turn_line[i]))
                    place++;
        }
    return place;
}

static const struct turn_who *turn_first(void)
{
    const struct turn_who *best = NULL;
    LONG i;

    for (i = 0; i < turn_waiting; i++)
        if (!best || turn_before(&turn_line[i], best))
            best = &turn_line[i];
    return best;
}

static void turn_leave(const char *name)
{
    LONG i, j;

    for (i = j = 0; i < turn_waiting; i++)
        if (!turn_same(turn_line[i].name, name))
            turn_line[j++] = turn_line[i];
    turn_waiting = j;
}

static void turn_queue(const char *name, UBYTE kind, UBYTE prio, ULONG now)
{
    LONG i;

    for (i = 0; i < turn_waiting; i++)
        if (turn_same(turn_line[i].name, name)) {
            turn_line[i].prio = prio;
            turn_line[i].seen = now;
            return;
        }
    if (turn_waiting == TURN_LINE)
        return;  /* a full line: this one asks again later */
    turn_copy(turn_line[i].name, name, TURN_NAME);
    turn_line[i].kind = kind;
    turn_line[i].prio = prio;
    turn_line[i].since = turn_line[i].seen = now;
    turn_waiting++;
}

/* Text for a refusal, plain ASCII, at most n - 1 characters. */
struct turn_msg {
    char *p;
    LONG left;
};

static void turn_say(struct turn_msg *m, const char *s)
{
    while (*s && m->left > 1) {
        *m->p++ = *s++;
        m->left--;
    }
    *m->p = 0;
}

static void turn_say_num(struct turn_msg *m, ULONG v)
{
    char d[12];
    LONG n = 0;

    do
        d[n++] = '0' + (char)(v % 10);
    while (v /= 10);
    while (n && m->left > 1) {
        *m->p++ = d[--n];
        m->left--;
    }
    *m->p = 0;
}

/* Why name may not act now, or why it was taken from it: the "busy" part. */
static void turn_busy(struct turn_msg *m, const char *name, ULONG now)
{
    LONG place = turn_place(name);
    const struct turn_who *first = turn_first();

    if (turn_lost[0] && turn_same(turn_lost, name)) {
        turn_say(m, "taken: ");
        turn_say(m, turn_lost_by);
        turn_say(m, " took over this Amiga ");
        turn_say_num(m, (now - turn_lost_at) / 1000);
        turn_say(m, " s ago");
        if (turn_lost_why[0]) {
            turn_say(m, " (");
            turn_say(m, turn_lost_why);
            turn_say(m, ")");
        }
        turn_say(m, ". ");
        turn_lost[0] = 0;  /* told once */
    }
    turn_say(m, "busy: ");
    if (turn_held) {
        turn_say(m, turn_holder.name[0] ? turn_holder.name : "someone");
        turn_say(m, " has this Amiga for ");
        turn_say_num(m, (turn_until - now + 999) / 1000);
        turn_say(m, " s more (priority ");
        turn_say_num(m, turn_holder.prio);
        turn_say(m, ")");
        if (turn_why[0]) {
            turn_say(m, ": ");
            turn_say(m, turn_why);
        }
    } else if (first) {
        turn_say(m, first->name);
        turn_say(m, " is next in line");
    }
    if (place) {
        turn_say(m, ". You are #");
        turn_say_num(m, place);
        turn_say(m, " in line");
    } else
        turn_say(m, ". Ask for a turn to wait in line");
}

/* May name (kind) change something now? 0, or TURN_REFUSED with the reason in
 * msg. A person may always; the PC tells by the text's first word what to do:
 * "person" try again in a moment, "handsoff" wait to be let back, "busy" and
 * "taken" wait for a turn. */
static LONG turn_check(const char *name, UBYTE kind, ULONG now, char *msg, LONG n)
{
    struct turn_msg m;
    const struct turn_who *first;

    m.p = msg;
    m.left = n;
    *msg = 0;
    if (kind == 'P')
        return 0;
    turn_expire(now);
    if (hands_off) {
        turn_say(&m, "handsoff: the person at the Amiga asked the agents to keep their hands off. "
                     "They give it back with the hotkey, Exchange or ARexx HANDSON");
        return TURN_REFUSED;
    }
    if (kind == 'A' && presence_ms && person_ms && now - person_ms < presence_ms) {
        turn_say(&m, "person: someone is using the Amiga's mouse or keyboard; try again in ");
        turn_say_num(&m, (presence_ms - (now - person_ms) + 999) / 1000);
        turn_say(&m, " s");
        return TURN_REFUSED;
    }
    if (turn_held) {
        if (turn_same(turn_holder.name, name))
            return 0;
    } else if (!(first = turn_first()) || turn_same(first->name, name))
        return 0;
    turn_busy(&m, name, now);
    return TURN_REFUSED;
}

/* HANDS take: 0 with the turn, TURN_REFUSED without (and a place in line with
 * TURN_WAIT). secs 0 is TURN_DEFAULT. */
static LONG turn_take(const char *name, UBYTE kind, UBYTE prio, ULONG secs, UWORD flags,
                      const char *why, ULONG now, char *msg, LONG n)
{
    struct turn_msg m;
    const struct turn_who *first;

    m.p = msg;
    m.left = n;
    *msg = 0;
    turn_expire(now);
    prio = kind == 'P' ? TURN_PERSON : prio >= TURN_PERSON ? TURN_PERSON - 1 : prio;
    secs = !secs ? TURN_DEFAULT : secs > TURN_MOST ? TURN_MOST : secs;
    if (turn_held && !turn_same(turn_holder.name, name)) {
        if (!((flags & TURN_OVER) && prio > turn_holder.prio)) {
            if (flags & TURN_WAIT)
                turn_queue(name, kind, prio, now);
            turn_busy(&m, name, now);
            return TURN_REFUSED;
        }
        turn_copy(turn_lost, turn_holder.name, TURN_NAME);  /* told on its next try */
        turn_copy(turn_lost_by, name, TURN_NAME);
        turn_copy(turn_lost_why, why, TURN_WHY);
        turn_lost_at = now;
        turn_say(&m, "took over from ");
        turn_say(&m, turn_lost);
        turn_held = FALSE;
    } else if (!turn_held && (first = turn_first()) && !turn_same(first->name, name) &&
               !((flags & TURN_OVER) && prio > first->prio)) {
        if (flags & TURN_WAIT)
            turn_queue(name, kind, prio, now);
        turn_busy(&m, name, now);
        return TURN_REFUSED;
    }
    if (!turn_held) {
        turn_copy(turn_holder.name, name, TURN_NAME);
        turn_holder.since = now;
    }
    turn_holder.kind = kind;
    turn_holder.prio = prio;
    turn_held = TRUE;
    turn_until = now + secs * 1000;
    turn_copy(turn_why, why, TURN_WHY);
    turn_leave(name);
    return 0;
}

/* HANDS give back: the turn ends and the place in line goes. TRUE if name had it. */
static BOOL turn_give(const char *name, ULONG now)
{
    BOOL had = turn_held && turn_same(turn_holder.name, name);

    turn_expire(now);
    if (had)
        turn_held = FALSE;
    turn_leave(name);
    return had;
}

/* ARexx ENDTURN: the person at the Amiga ends whoever's turn it is. */
static BOOL turn_end(void)
{
    BOOL had = turn_held;

    turn_held = FALSE;
    return had;
}

/* ---- notice queue ------------------------------------------------------ */

/* NOTICE (57): the PC sends a line when something ended or went wrong and the
 * user asked for it on the Amiga too. Nothing comes unless they turned that on,
 * so the window below never opens by itself. A channel process only queues the
 * line here, a short copy under Forbid; the main loop shows it. Plain C on
 * purpose: tests/test_notice_c.py builds this part for the PC. */
#define NOTICE_LINES 4
#define NOTICE_TEXT 120
#define NOTICE_MS 10000  /* how long the window stays, plus 2 s a line */

static char notice_text[NOTICE_LINES][NOTICE_TEXT + 1];  /* the newest last */
static volatile LONG notice_count;  /* lines since the window last closed */
static volatile BOOL notice_new;  /* lines not on screen yet */

static void notice_push(const char *text, LONG len)
{
    LONG i;
    UBYTE ch;

    if (len > NOTICE_TEXT)
        len = NOTICE_TEXT;
    if (len < 0)
        len = 0;
    Forbid();
    for (i = 0; i < NOTICE_LINES - 1; i++)
        memcpy(notice_text[i], notice_text[i + 1], NOTICE_TEXT + 1);
    for (i = 0; i < len; i++) {
        ch = (UBYTE)text[i];
        notice_text[NOTICE_LINES - 1][i] = ch < 32 || (ch >= 127 && ch < 160) ? ' ' : (char)ch;
    }
    notice_text[NOTICE_LINES - 1][len] = 0;
    notice_count++;
    notice_new = TRUE;
    Permit();
}

/* A copy of the lines and their count, taken under Forbid; marks them seen. */
static LONG notice_take(char lines[NOTICE_LINES][NOTICE_TEXT + 1])
{
    LONG count;

    Forbid();
    memcpy(lines, notice_text, sizeof(notice_text));
    count = notice_count;
    notice_new = FALSE;
    Permit();
    return count;
}

/* Everything shown: the next notice starts a window of its own. */
static void notice_forget(void)
{
    Forbid();
    memset(notice_text, 0, sizeof(notice_text));
    notice_count = 0;
    notice_new = FALSE;
    Permit();
}

/* "Amigent", or "Amigent: 7 notices" when several came; the lines to show. */
static LONG notice_title(char *title, LONG count)
{
    char digits[12];
    LONG n = 0, i = 0;
    ULONG v = count > 0 ? (ULONG)count : 0;

    strcpy(title, "Amigent");
    if (count > 1) {
        do {
            digits[n++] = (char)('0' + v % 10);
            v /= 10;
        } while (v && n < 11);
        strcat(title, ": ");
        i = strlen(title);
        while (n)
            title[i++] = digits[--n];
        title[i] = 0;
        strcat(title, " notices");
    }
    return count < NOTICE_LINES ? (count > 0 ? count : 0) : NOTICE_LINES;
}

/* ---- notice window ----------------------------------------------------- */

/* On the default public screen and only while it is in front, so it never
 * draws over a game's own screen; a program that switched the OS off has the
 * main loop stopped anyway, and the lines wait. Never active, so it takes no
 * keys from anyone. It closes by itself, or with its close gadget. */
static struct Window *notice_win;
static LONG notice_shown;  /* lines the window has room for */
static ULONG notice_until;
static char notice_title_text[32];

static void notice_close(void)
{
    if (notice_win)
        CloseWindow(notice_win);
    notice_win = NULL;
}

static void notice_draw(void)
{
    char lines[NOTICE_LINES][NOTICE_TEXT + 1];
    struct RastPort *rp = notice_win->RPort;
    struct TextExtent te;
    LONG i, n, y, room, fit;

    n = notice_title(notice_title_text, notice_take(lines));
    SetWindowTitles(notice_win, (UBYTE *)notice_title_text, (UBYTE *)~0);
    SetAPen(rp, 0);
    RectFill(rp, notice_win->BorderLeft, notice_win->BorderTop,
             notice_win->Width - notice_win->BorderRight - 1,
             notice_win->Height - notice_win->BorderBottom - 1);
    SetAPen(rp, 1);
    SetDrMd(rp, JAM1);
    room = notice_win->Width - notice_win->BorderLeft - notice_win->BorderRight - 12;
    y = notice_win->BorderTop + 3 + rp->TxBaseline;
    for (i = NOTICE_LINES - n; i < NOTICE_LINES && room > 0; i++, y += rp->TxHeight + 2) {
        fit = TextFit(rp, (STRPTR)lines[i], strlen(lines[i]), &te, NULL, 1, room, 32767);
        Move(rp, notice_win->BorderLeft + 6, y);
        Text(rp, (STRPTR)lines[i], fit);
    }
}

static void notice_open(void)
{
    char lines[NOTICE_LINES][NOTICE_TEXT + 1];
    struct Screen *scr;
    LONG i, n, w = 0, len;

    if (pause_end || !(scr = LockPubScreen(NULL)))
        return;
    if (scr != IntuitionBase->FirstScreen) {  /* a game or another screen is in front: later */
        UnlockPubScreen(NULL, scr);
        return;
    }
    Forbid();
    memcpy(lines, notice_text, sizeof(notice_text));
    n = notice_count;
    Permit();
    n = notice_title(notice_title_text, n);
    for (i = NOTICE_LINES - n; i < NOTICE_LINES; i++) {
        len = TextLength(&scr->RastPort, (STRPTR)lines[i], strlen(lines[i]));
        if (len > w)
            w = len;
    }
    w += 12;
    if (w < 200)
        w = 200;
    if (w > scr->Width * 2 / 3)
        w = scr->Width * 2 / 3;
    notice_win = OpenWindowTags(NULL,
        WA_PubScreen, (ULONG)scr,
        WA_Left, scr->Width - w - scr->WBorLeft - scr->WBorRight - 4,
        WA_Top, scr->BarHeight + 3,
        WA_InnerWidth, w, WA_InnerHeight, n * (scr->RastPort.TxHeight + 2) + 6,
        WA_Title, (ULONG)notice_title_text,
        WA_DragBar, TRUE, WA_DepthGadget, TRUE, WA_CloseGadget, TRUE,
        WA_SmartRefresh, TRUE, WA_NoCareRefresh, TRUE, WA_Activate, FALSE, WA_RMBTrap, TRUE,
        WA_AutoAdjust, TRUE, WA_IDCMP, IDCMP_CLOSEWINDOW, TAG_END);
    UnlockPubScreen(NULL, scr);
    if (!notice_win)
        return;  /* no memory just now: the lines wait for the next second */
    notice_shown = n;
    notice_until = now_ms() + NOTICE_MS + 2000 * n;
    notice_draw();
}

/* Once a round of the main loop: open, refresh or close the window. */
static void notice_tick(void)
{
    struct IntuiMessage *m;
    BOOL closed = FALSE;
    LONG count;

    if (!notice_win && !notice_new)
        return;
    if (notice_win) {
        while ((m = (struct IntuiMessage *)GetMsg(notice_win->UserPort))) {
            if (m->Class == IDCMP_CLOSEWINDOW)
                closed = TRUE;
            ReplyMsg((struct Message *)m);
        }
        if (!closed && notice_new) {
            Forbid();
            count = notice_count;
            Permit();
            if ((count < NOTICE_LINES ? count : NOTICE_LINES) == notice_shown) {
                notice_until = now_ms() + NOTICE_MS + 2000 * notice_shown;
                notice_draw();
                return;
            }
            notice_close();  /* more lines than room: open again, taller */
        } else if (closed || (LONG)(now_ms() - notice_until) >= 0) {
            notice_close();
            notice_forget();
            return;
        } else
            return;
    }
    notice_open();
}

/* A task's name, and its command when a Shell runs one. */
static void t_who(struct text *t, struct Task *task)
{
    if (!task) {
        t_chr(t, '-');
        return;
    }
    t_hex(t, (ULONG)task);
    t_chr(t, ' ');
    t_str(t, (const UBYTE *)(TypeOfMem(task) && task->tc_Node.ln_Name ? task->tc_Node.ln_Name : "?"), FALSE);
    if (TypeOfMem(task) && task->tc_Node.ln_Type == NT_PROCESS && ((struct Process *)task)->pr_CLI) {
        const UBYTE *cmd = cli_command((struct Process *)task);
        LONG k;

        if (cmd && cmd[0]) {
            t_str(t, (const UBYTE *)" (", FALSE);
            for (k = 1; k <= cmd[0]; k++)
                t_chr(t, cmd[k] < ' ' ? ' ' : cmd[k]);
            t_chr(t, ')');
        }
    }
}

/* K  kind  address  what  owner  nest  queue  waiters (", " between, s: shared) */
static void t_sem(struct text *t, const char *kind, APTR at, const UBYTE *what,
                  struct SignalSemaphore *sem)
{
    struct SemaphoreRequest *r;
    LONG n = 0;

    t_chr(t, 'K');
    t_tab(t);
    t_str(t, (const UBYTE *)kind, FALSE);
    t_tab(t);
    t_hex(t, (ULONG)at);
    t_tab(t);
    t_str(t, what ? what : (const UBYTE *)"", FALSE);
    t_tab(t);
    t_who(t, sem->ss_Owner);
    t_tab(t);
    t_num(t, sem->ss_NestCount);
    t_tab(t);
    t_num(t, sem->ss_QueueCount);
    t_tab(t);
    for (r = (struct SemaphoreRequest *)sem->ss_WaitQueue.mlh_Head;
         r->sr_Link.mln_Succ && n < 16; r = (struct SemaphoreRequest *)r->sr_Link.mln_Succ, n++) {
        ULONG w = (ULONG)r->sr_Waiter;

        if (n)
            t_str(t, (const UBYTE *)", ", FALSE);
        t_who(t, (struct Task *)(w & ~1UL));
        if (w & 1)
            t_str(t, (const UBYTE *)" s", FALSE);
    }
    t_chr(t, '\n');
}

/* Who holds the layer locks of a screen and its windows, and who waits.
 * Only Forbid, never LockIBase or LockLayerInfo: the point is to look at a
 * screen that may be stuck in them. */
static BOOL c_locks(struct link *l, UWORD len)
{
    struct text t = {0};
    struct Screen *s;
    struct Window *w;
    struct Layer *ly;
    BOOL alive;
    ULONG want;

    if (!c_address(l, len, &want, &alive))
        return alive ? c_fault(l, ERROR_NO_FREE_STORE) : FALSE;
    Forbid();
    for (s = IntuitionBase->FirstScreen; want && s && (ULONG)s != want; s = s->NextScreen)
        ;
    if (!s)
        s = IntuitionBase->FirstScreen;
    if (s) {
        t_sem(&t, "layerinfo", s, screen_title(s), &s->LayerInfo.Lock);
        for (ly = s->LayerInfo.top_layer; ly; ly = ly->back) {
            for (w = s->FirstWindow; w && w->WLayer != ly; w = w->NextWindow)
                ;
            if (w)
                t_sem(&t, "window", w, w->Title, &ly->Lock);
            else if (ly->Lock.ss_Owner || ly->Lock.ss_QueueCount >= 0)
                t_sem(&t, "layer", ly, NULL, &ly->Lock);
        }
    }
    if (GfxBase->ActiViewCprSemaphore)
        t_sem(&t, "view", GfxBase->ActiViewCprSemaphore, (const UBYTE *)"graphics ActiView",
              GfxBase->ActiViewCprSemaphore);
    Permit();
    return c_text(l, &t);
}

#define CPU_SLOTS 64

struct cpu_slot {
    struct Task *task;
    ULONG n;
    char name[40];
};

/* What runs, sampled every ms milliseconds for secs seconds by a task above
 * everything else: each time it wakes, the head of TaskReady is what it
 * interrupted (or the one next in turn at that priority), none means idle.
 * The PC asks once; no traffic while it samples. */
static BOOL c_cpu(struct link *l, UWORD secs, UWORD ms)
{
    struct text t = {0};
    struct MsgPort *port;
    struct timerequest *tr;
    struct cpu_slot *slot;
    struct Task *me = FindTask(NULL);
    ULONG samples, i, idle = 0, other = 0, disp0 = SysBase->DispCount, idle0 = SysBase->IdleCount;
    LONG used = 0, k, old;

    if (secs < 1) secs = 1;
    if (secs > 60) secs = 60;
    if (ms < 2) ms = 2;
    if (ms > 1000) ms = 1000;
    samples = (ULONG)secs * 1000 / ms;
    if (!(slot = AllocVec(sizeof(*slot) * CPU_SLOTS, MEMF_ANY | MEMF_CLEAR)))
        return c_fault(l, ERROR_NO_FREE_STORE);
    if (!(port = CreateMsgPort())) {
        FreeVec(slot);
        return c_fault(l, ERROR_NO_FREE_STORE);
    }
    tr = (struct timerequest *)CreateIORequest(port, sizeof(*tr));
    if (!tr || OpenDevice((CONST_STRPTR)TIMERNAME, UNIT_MICROHZ, (struct IORequest *)tr, 0)) {
        if (tr)
            DeleteIORequest((struct IORequest *)tr);
        DeleteMsgPort(port);
        FreeVec(slot);
        return c_fail(l, 1, "timer.device did not open");
    }
    mon_say('C', "measure CPU load", NULL);
    quiet_monitor(secs + 2);
    old = SetTaskPri(me, 30);
    for (i = 0; i < samples; i++) {
        struct Node *n;

        tr->tr_node.io_Command = TR_ADDREQUEST;
        tr->tr_time.tv_secs = ms / 1000;
        tr->tr_time.tv_micro = (ms % 1000) * 1000UL;
        DoIO((struct IORequest *)tr);
        Forbid();
        n = SysBase->TaskReady.lh_Head;
        if (!n->ln_Succ)
            idle++;
        else {
            for (k = 0; k < used && slot[k].task != (struct Task *)n; k++)
                ;
            if (k == used && used < CPU_SLOTS) {
                slot[k].task = (struct Task *)n;
                strncpy(slot[k].name, n->ln_Name ? n->ln_Name : "?", sizeof(slot[k].name) - 1);
                used++;
            }
            if (k < used)
                slot[k].n++;
            else
                other++;
        }
        Permit();
    }
    SetTaskPri(me, old);
    quiet_monitor(0);
    CloseDevice((struct IORequest *)tr);
    DeleteIORequest((struct IORequest *)tr);
    DeleteMsgPort(port);
    /* N  samples  ms  idle  other  dispatches  idle_count (exec's counters meanwhile) */
    t_chr(&t, 'N');
    t_tab(&t);
    t_num(&t, samples);
    t_tab(&t);
    t_num(&t, ms);
    t_tab(&t);
    t_num(&t, idle);
    t_tab(&t);
    t_num(&t, other);
    t_tab(&t);
    t_num(&t, SysBase->DispCount - disp0);
    t_tab(&t);
    t_num(&t, SysBase->IdleCount - idle0);
    t_chr(&t, '\n');
    for (k = 0; k < used; k++) {  /* C  address  samples  name */
        t_chr(&t, 'C');
        t_tab(&t);
        t_hex(&t, (ULONG)slot[k].task);
        t_tab(&t);
        t_num(&t, slot[k].n);
        t_tab(&t);
        t_str(&t, (const UBYTE *)slot[k].name, FALSE);
        t_chr(&t, '\n');
    }
    FreeVec(slot);
    return c_text(l, &t);
}

static void drag_event(struct IOStdReq *io, struct InputEvent *ev)
{
    GetSysTime(&ev->ie_TimeStamp);
    io->io_Command = IND_WRITEEVENT;
    io->io_Data = ev;
    io->io_Length = sizeof(*ev);
    io->io_Flags = 0;
    own_begin();
    DoIO((struct IORequest *)io);
    own_end();
}

static void drag_to(struct IOStdReq *io, struct Screen *s, WORD x, WORD y, BOOL down)
{
    struct InputEvent ev;
    struct IEPointerPixel pp;

    pp.iepp_Screen = s;
    pp.iepp_Position.X = x;
    pp.iepp_Position.Y = y;
    memset(&ev, 0, sizeof(ev));
    ev.ie_Class = IECLASS_NEWPOINTERPOS;
    ev.ie_SubClass = IESUBCLASS_PIXEL;
    ev.ie_Qualifier = down ? IEQUALIFIER_LEFTBUTTON : 0;
    ev.ie_EventAddress = &pp;
    drag_event(io, &ev);
}

static void drag_button(struct IOStdReq *io, BOOL down)
{
    struct InputEvent ev;

    memset(&ev, 0, sizeof(ev));
    ev.ie_Class = IECLASS_RAWMOUSE;
    ev.ie_Code = IECODE_LBUTTON | (down ? 0 : IECODE_UP_PREFIX);
    ev.ie_Qualifier = IEQUALIFIER_RELATIVEMOUSE | (down ? IEQUALIFIER_LEFTBUTTON : 0);
    drag_event(io, &ev);
}

/* The window whose layer is frontmost at x,y on s; call under Forbid. */
static struct Window *window_at(struct Screen *s, LONG x, LONG y)
{
    struct Layer *ly;
    struct Window *w;

    for (ly = s->LayerInfo.top_layer; ly; ly = ly->back)
        if (x >= ly->bounds.MinX && x <= ly->bounds.MaxX && y >= ly->bounds.MinY && y <= ly->bounds.MaxY) {
            for (w = s->FirstWindow; w && w->WLayer != ly; w = w->NextWindow)
                ;
            return w;
        }
    return NULL;
}

/* Drag a window by its title bar, as a hand would, and time every step:
 * pattern 0 zigzag (8 steps one way, 8 back), 1 jumps (4 steps' worth each
 * way in turn). Runs at priority 21, above input.device. One line a step:
 * D  step  x  y  event_us  frame_us  left  top  mouse_x  mouse_y */
static BOOL c_drag(struct link *l, UBYTE pattern, UWORD len, UWORD steps, UWORD step)
{
    struct text t = {0};
    struct MsgPort *port;
    struct IOStdReq *io;
    struct Screen *s;
    struct Window *w, *hit = NULL;
    struct Gadget *g;
    struct Task *me = FindTask(NULL);
    struct EClockVal e0;
    LONG box[4], x, y, x0 = 0, y0 = 0, i, old, dx;
    BOOL alive, found = FALSE;
    ULONG want, frame_us;

    if (!c_address(l, len, &want, &alive))
        return alive ? c_fault(l, ERROR_NO_FREE_STORE) : FALSE;
    if (steps < 2) steps = 2;
    if (steps > 512) steps = 512;
    if (step < 1) step = 1;
    if (step > 64) step = 64;
    Forbid();
    s = IntuitionBase->FirstScreen;
    for (w = s ? s->FirstWindow : NULL; w && (ULONG)w != want; w = w->NextWindow)
        ;
    if (w) {
        for (g = w->FirstGadget; g; g = g->NextGadget)
            if ((g->GadgetType & GTYP_SYSGADGET) && (g->GadgetType & GTYP_SYSTYPEMASK) == GTYP_WDRAGGING) {
                gadget_box(w, g, box);
                found = TRUE;
                break;
            }
    }
    if (found) {
        x0 = box[0] + box[2] / 2;
        y0 = box[1] + box[3] / 2;
        hit = window_at(s, x0, y0);
    }
    Permit();
    if (!w)
        return c_fail(l, 1, "no such window on the front screen");
    if (!found)
        return c_fail(l, 1, "the window has no title bar to drag");
    if (hit != w)
        return c_fail(l, 1, "another window covers its title bar; bring it to the front first");
    if (!(port = CreateMsgPort()))
        return c_fault(l, ERROR_NO_FREE_STORE);
    io = (struct IOStdReq *)CreateIORequest(port, sizeof(*io));
    if (!io || OpenDevice((CONST_STRPTR)"input.device", 0, (struct IORequest *)io, 0)) {
        if (io)
            DeleteIORequest((struct IORequest *)io);
        DeleteMsgPort(port);
        return c_fail(l, 1, "input.device did not open");
    }
    mon_say('C', "measure window dragging", NULL);
    quiet_monitor(steps / 25 + 5);
    old = SetTaskPri(me, 21);
    drag_to(io, s, x0, y0, FALSE);
    WaitTOF();
    drag_button(io, TRUE);
    WaitTOF();
    WaitTOF();
    x = x0;
    y = y0;
    for (i = 0; i < steps; i++) {
        dx = pattern == 1 ? ((i & 1) ? -4 * step : 4 * step) : (((i >> 3) & 1) ? -step : step);
        x += dx;
        ReadEClock(&e0);
        drag_to(io, s, x, y, TRUE);
        frame_us = eclock_us(&e0);  /* the event, until input.device took it */
        WaitTOF();
        t_chr(&t, 'D');
        t_tab(&t);
        t_num(&t, i);
        t_tab(&t);
        t_num(&t, x);
        t_tab(&t);
        t_num(&t, y);
        t_tab(&t);
        t_num(&t, frame_us);
        t_tab(&t);
        t_num(&t, eclock_us(&e0));  /* until the next frame began */
        t_tab(&t);
        t_num(&t, w->LeftEdge);
        t_tab(&t);
        t_num(&t, w->TopEdge);
        t_tab(&t);
        t_num(&t, s->MouseX);
        t_tab(&t);
        t_num(&t, s->MouseY);
        t_chr(&t, '\n');
    }
    drag_button(io, FALSE);
    SetTaskPri(me, old);
    quiet_monitor(0);
    CloseDevice((struct IORequest *)io);
    DeleteIORequest((struct IORequest *)io);
    DeleteMsgPort(port);
    return c_text(l, &t);
}

/* ---- Emu68: what runs on the Raspberry Pi, and its JIT settings ---------
 *
 * Emu68 (the 68k JIT on a PiStorm and other Pi boards) offers the Amiga side
 * devicetree.resource with its own /emu68 node, the Pi firmware's mailbox,
 * and control registers that MOVEC reads and writes (docs/internals/
 * ControlRegisters.md in the Emu68 sources). Nothing here touches a control
 * register before /emu68 with an idstring was found: on any other 68k the
 * MOVEC would be an illegal instruction. Only the JIT fields Emu68 documents
 * as changeable can be written, and only in memory: nothing goes to the SD card.
 * Built with vbcc only; other builds answer emu68=0. */

#ifdef __VBCC__
#define EMU68_BUILT 1
APTR __DT_OpenKey(__reg("a6") APTR, __reg("a0") const char *name) = "\tjsr\t-6(a6)";
void __DT_CloseKey(__reg("a6") APTR, __reg("a0") APTR key) = "\tjsr\t-12(a6)";
APTR __DT_FindProperty(__reg("a6") APTR, __reg("a0") APTR key, __reg("a1") const char *name) = "\tjsr\t-24(a6)";
ULONG __DT_GetPropLen(__reg("a6") APTR, __reg("a0") APTR prop) = "\tjsr\t-36(a6)";
APTR __DT_GetPropValue(__reg("a6") APTR, __reg("a0") APTR prop) = "\tjsr\t-48(a6)";
void __MB_RawCommand(__reg("a6") APTR, __reg("a0") ULONG *command) = "\tjsr\t-6(a6)";
/* Supervisor mode only. MOVEC Rc,D0 is $4e7a,$0xxx; MOVEC D0,Rc is $4e7b,$0xxx. */
void emu68_movec_all(__reg("a0") ULONG *r) =
    "\tdc.w\t$4e7a,$00e0\n\tmove.l\td0,(a0)+\n"   /* CNTFRQ */
    "\tdc.w\t$4e7a,$00e2\n\tmove.l\td0,(a0)+\n"   /* CNTVALHI */
    "\tdc.w\t$4e7a,$00e1\n\tmove.l\td0,(a0)+\n"   /* CNTVALLO */
    "\tdc.w\t$4e7a,$00e2\n\tmove.l\td0,(a0)+\n"   /* CNTVALHI again */
    "\tdc.w\t$4e7a,$00e4\n\tmove.l\td0,(a0)+\n"   /* INSNCNTHI */
    "\tdc.w\t$4e7a,$00e3\n\tmove.l\td0,(a0)+\n"   /* INSNCNTLO */
    "\tdc.w\t$4e7a,$00e4\n\tmove.l\td0,(a0)+\n"
    "\tdc.w\t$4e7a,$00e6\n\tmove.l\td0,(a0)+\n"   /* ARMCNTHI */
    "\tdc.w\t$4e7a,$00e5\n\tmove.l\td0,(a0)+\n"   /* ARMCNTLO */
    "\tdc.w\t$4e7a,$00e6\n\tmove.l\td0,(a0)+\n"
    "\tdc.w\t$4e7a,$00e7\n\tmove.l\td0,(a0)+\n"   /* JITSIZE */
    "\tdc.w\t$4e7a,$00e8\n\tmove.l\td0,(a0)+\n"   /* JITFREE */
    "\tdc.w\t$4e7a,$00e9\n\tmove.l\td0,(a0)+\n"   /* JITCOUNT */
    "\tdc.w\t$4e7a,$00ea\n\tmove.l\td0,(a0)+\n"   /* JITSCFTHRESH */
    "\tdc.w\t$4e7a,$00eb\n\tmove.l\td0,(a0)+\n"   /* JITCTRL */
    "\tdc.w\t$4e7a,$00ec\n\tmove.l\td0,(a0)+\n"   /* JITCMISS */
    "\tdc.w\t$4e7a,$01e0\n\tmove.l\td0,(a0)+\n"   /* JITCTRL2 */
    "\tdc.w\t$4e7a,$0002\n\tmove.l\td0,(a0)";     /* CACR */
void emu68_movec_set(__reg("a0") ULONG *v) =
    "\tmove.l\t(a0)+,d0\n\tdc.w\t$4e7b,$00ea\n"   /* JITSCFTHRESH */
    "\tmove.l\t(a0)+,d0\n\tdc.w\t$4e7b,$00eb\n"   /* JITCTRL */
    "\tmove.l\t(a0),d0\n\tdc.w\t$4e7b,$01e0";     /* JITCTRL2 */
#else
#define EMU68_BUILT 0
#endif

#define E68_REGS 18
#define E68_SFTHRESH 13
#define E68_JITCTRL 14
#define E68_JITCTRL2 16
/* The fields Emu68 documents as settable: JITCTRL soft flush, loop count,
 * inline range, instruction depth; JITCTRL2 chip and DBF slowdown, CCR scan
 * depth, chip slowdown ratio, blitter wait. Debug registers are not offered. */
#define E68_CTRL_MASK 0xFFFFFFF1UL
#define E68_CTRL2_MASK 0x00000FFBUL

static APTR dt_base;

static APTR dt_prop(const char *key, const char *name, ULONG *len)
{
#if EMU68_BUILT
    APTR k, p, v = NULL;

    if (!dt_base || !(k = __DT_OpenKey(dt_base, key)))
        return NULL;
    if ((p = __DT_FindProperty(dt_base, k, name))) {
        v = __DT_GetPropValue(dt_base, p);
        if (len)
            *len = __DT_GetPropLen(dt_base, p);
    }
    __DT_CloseKey(dt_base, k);
    return v;
#else
    return NULL;
#endif
}

/* Emu68 for certain: its devicetree.resource has an /emu68 node with an idstring. */
static BOOL emu68_present(void)
{
#if EMU68_BUILT
    ULONG len = 0;

    if (!dt_base)
        dt_base = OpenResource("devicetree.resource");
    return dt_base && dt_prop("/emu68", "idstring", &len) && len > 1;
#else
    return FALSE;
#endif
}

/* All counters and settings; the 64 bit counters read again until their high half stands still. */
static void emu68_read(ULONG *r)
{
#if EMU68_BUILT
    LONG tries;
    APTR ssp;

    for (tries = 0; tries < 8; tries++) {
        ssp = SuperState();
        emu68_movec_all(r);
        if (ssp)
            UserState(ssp);
        if (r[1] == r[3] && r[4] == r[6] && r[7] == r[9])
            break;
    }
#endif
}

/* Set the documented fields; the other bits stay. ea, eb, 1e0 as reg, value, mask. */
static void emu68_write(const ULONG *want, ULONG n)
{
#if EMU68_BUILT
    ULONG r[E68_REGS], v[3], i;
    APTR ssp;

    Disable();  /* read, change, write in one go: no other tool in between */
    ssp = SuperState();
    emu68_movec_all(r);
    v[0] = r[E68_SFTHRESH];
    v[1] = r[E68_JITCTRL];
    v[2] = r[E68_JITCTRL2];
    for (i = 0; i < n; i++) {
        ULONG reg = want[i * 3], val = want[i * 3 + 1], mask = want[i * 3 + 2];
        LONG at = reg == 0xea ? 0 : reg == 0xeb ? 1 : reg == 0x1e0 ? 2 : -1;

        if (at < 0)
            continue;
        mask &= at == 0 ? 0xFFFFFFFFUL : at == 1 ? E68_CTRL_MASK : E68_CTRL2_MASK;
        v[at] = (v[at] & ~mask) | (val & mask);
    }
    emu68_movec_set(v);
    if (ssp)
        UserState(ssp);
    Enable();
    CacheClearU();  /* on Emu68 this flushes the JIT cache: the new settings apply from now */
#endif
}

/* A Pi firmware property request with one tag: value words in v (two at most).
 * Through mailbox.resource when there is one, else as EmuControl does it, at
 * the mailbox found in the device tree, under Forbid and with a time limit. */
static APTR mb_base;
static volatile ULONG *mb_regs;
static BOOL mb_looked;

static void mb_find(void)
{
#if EMU68_BUILT
    const char *alias;
    const ULONG *reg, *ranges, *cells;
    ULONG addr = 1, cpu = 1, len;

    mb_looked = TRUE;
    if ((mb_base = OpenResource("mailbox.resource")))
        return;
    if (!(alias = dt_prop("/aliases", "mailbox", NULL)))
        return;
    if ((cells = dt_prop("/soc", "#address-cells", NULL)))
        addr = *cells;
    if ((cells = dt_prop("/", "#address-cells", NULL)))
        cpu = *cells;
    if (addr < 1 || addr > 3 || cpu < 1 || cpu > 3)
        return;
    reg = dt_prop(alias, "reg", &len);
    ranges = dt_prop("/soc", "ranges", NULL);
    if (!reg || len < addr * 4 || !ranges)
        return;
    mb_regs = (volatile ULONG *)(reg[addr - 1] - ranges[addr - 1] + ranges[addr + cpu - 1]);
#endif
}

static ULONG le32(ULONG x)
{
    return x >> 24 | (x >> 8 & 0xFF00) | (x << 8 & 0xFF0000) | x << 24;
}

static BOOL mb_tag(ULONG tag, ULONG words, ULONG *v)
{
#if EMU68_BUILT
    /* In the Pi's own memory, never on a stack that might be Chip RAM across the bus */
    ULONG *raw = AllocMem(64, MEMF_FAST | MEMF_PUBLIC | MEMF_CLEAR);
    ULONG *m = (ULONG *)(((ULONG)raw + 15) & ~15UL), i, len = 32;
    BOOL ok = FALSE;

    if (!raw)
        return FALSE;
    if (!mb_looked)
        mb_find();
    m[0] = 32;
    m[1] = 0;
    m[2] = tag;
    m[3] = 8;
    m[4] = 0;
    m[5] = v[0];
    m[6] = words > 1 ? v[1] : 0;
    m[7] = 0;
    if (mb_base) {
        __MB_RawCommand(mb_base, m);
    } else if (mb_regs) {
        volatile ULONG *rd = mb_regs, *st = mb_regs + 6, *wr = mb_regs + 8;
        ULONG got = 0, spin;

        for (i = 0; i < 8; i++)
            m[i] = le32(m[i]);
        Forbid();
        CachePreDMA(m, &len, 0);
        for (spin = 0; spin < 200000 && (le32(*st) & 0x80000000UL); spin++)
            ;
        if (spin < 200000) {
            *wr = le32(((ULONG)m & ~15UL) | 8);
            for (spin = 0; spin < 2000000; spin++) {
                if (le32(*st) & 0x40000000UL)
                    continue;
                got = le32(*rd);
                if ((got & 15) == 8)
                    break;
            }
        }
        CachePostDMA(m, &len, 0);
        Permit();
        for (i = 0; i < 8; i++)
            m[i] = le32(m[i]);
        if ((got & 15) != 8)
            m[1] = 0;
    } else
        m[1] = 0;
    ok = m[1] == 0x80000000UL && (m[4] & 0x80000000UL);
    if (ok) {
        v[0] = m[5];
        if (words > 1)
            v[1] = m[6];
    }
    FreeMem(raw, 64);
    return ok;
#else
    return FALSE;
#endif
}

/* A device tree string, as long as it is (bootargs pass the 256 of t_str). */
static void t_prop(struct text *t, const char *out, const char *key, const char *name)
{
    ULONG len = 0, i;
    const UBYTE *v = dt_prop(key, name, &len);

    if (!v || !len)
        return;
    if (len > 4096)
        len = 4096;
    while (len && !v[len - 1])
        len--;
    /* not written as one literal: Version would take that for amigentd's own $VER */
    if (len >= 6 && v[0] == '$' && !strncmp((const char *)v + 1, "VER: ", 5)) {
        v += 6;
        len -= 6;
    }
    t_str(t, (const UBYTE *)out, FALSE);
    t_chr(t, '=');
    for (i = 0; i < len; i++)
        t_chr(t, v[i] < ' ' ? ' ' : v[i]);
    t_chr(t, '\n');
}

static void t_hexpair(struct text *t, const char *key, ULONG v)
{
    t_str(t, (const UBYTE *)key, FALSE);
    t_chr(t, '=');
    t_hex(t, v);
    t_chr(t, '\n');
}

static void t_mb(struct text *t, const char *key, ULONG tag, ULONG id)
{
    ULONG v[2];

    v[0] = id;
    v[1] = 0;
    if (mb_tag(tag, 2, v))
        t_pair(t, key, v[1]);
}

/* emu68=0 without Emu68 and nothing else. what: 0 all, 2 counters and settings only. */
static void emu68_text(struct text *t, UBYTE what)
{
    ULONG r[E68_REGS], v[2];
    const ULONG *ver;
    ULONG len = 0;

    if (!emu68_present()) {
        t_pair(t, "emu68", 0);
        if (!EMU68_BUILT)
            t_str(t, (const UBYTE *)"why=not in this amigentd build\n", FALSE);
        return;
    }
    t_pair(t, "emu68", 1);
    emu68_read(r);
    t_pair(t, "cntfrq", r[0]);
    t_hexpair(t, "cnt_hi", r[1]);
    t_hexpair(t, "cnt_lo", r[2]);
    t_hexpair(t, "insn_hi", r[4]);
    t_hexpair(t, "insn_lo", r[5]);
    t_hexpair(t, "arm_hi", r[7]);
    t_hexpair(t, "arm_lo", r[8]);
    t_pair(t, "jit_size", r[10]);
    t_pair(t, "jit_free", r[11]);
    t_pair(t, "jit_count", r[12]);
    t_pair(t, "jit_sfthresh", r[13]);
    t_hexpair(t, "jitctrl", r[14]);
    t_pair(t, "jit_cmiss", r[15]);
    t_hexpair(t, "jitctrl2", r[16]);
    t_hexpair(t, "cacr", r[17]);
    if (what == 2)
        return;
    t_prop(t, "idstring", "/emu68", "idstring");
    if ((ver = dt_prop("/emu68", "version", &len)) && len >= 12) {
        t_str(t, (const UBYTE *)"version=", FALSE);
        t_num(t, ver[0]);
        t_chr(t, '.');
        t_num(t, ver[1]);
        t_chr(t, '.');
        t_num(t, ver[2]);
        t_chr(t, '\n');
    }
    t_prop(t, "git", "/emu68", "git-hash");
    t_prop(t, "variant", "/emu68", "variant");
    t_prop(t, "model", "/", "model");
    t_prop(t, "compatible", "/", "compatible");
    t_prop(t, "bootargs", "/chosen", "bootargs");
    if ((ver = dt_prop("/emu68", "m68k-jit-size", &len)) && len >= 4)
        t_pair(t, "jit_size_mb", ver[0]);
    v[0] = 0;
    if (mb_tag(0x00010002, 1, v))  /* board revision: model and memory size */
        t_hexpair(t, "board_revision", v[0]);
    v[0] = 0;
    if (mb_tag(0x00000001, 1, v))
        t_pair(t, "firmware", v[0]);
    t_mb(t, "temp", 0x00030006, 0);  /* millidegrees Celsius */
    t_mb(t, "temp_max", 0x0003000a, 0);
    t_mb(t, "arm_clock", 0x00030002, 3);  /* Hz: set, measured, highest */
    t_mb(t, "arm_clock_measured", 0x00030047, 3);
    t_mb(t, "arm_clock_max", 0x00030004, 3);
    t_mb(t, "core_volt", 0x00030003, 1);  /* microvolts */
    v[0] = 0;
    if (mb_tag(0x00030046, 1, v))  /* under-voltage and throttling, now and since power on */
        t_hexpair(t, "throttled", v[0]);
    t_str(t, (const UBYTE *)(mb_base ? "mailbox=resource\n" : mb_regs ? "mailbox=direct\n" : "mailbox=none\n"), FALSE);
}

/* EMU68: c[1] 0 what runs and how it is, 2 counters only; 1 sets the JIT fields
 * sent as reg, value, mask (three longs each), then answers as 2. */
static BOOL c_emu68(struct link *l, UBYTE op, UWORD len)
{
    struct text t = {0};

    if (op == 1) {
        BOOL alive;
        ULONG *want = (ULONG *)c_name(l, len, &alive);

        if (!want)
            return alive ? c_fault(l, ERROR_NO_FREE_STORE) : FALSE;
        if (!emu68_present()) {
            FreeVec(want);
            return c_fail(l, 1, "not Emu68");
        }
        mon_say('C', "Emu68 JIT settings", NULL);
        emu68_write(want, len / 12 > 8 ? 8 : len / 12);
        FreeVec(want);
        op = 2;
    } else if (len && !l_skip(l, len, IO_SECONDS))
        return FALSE;
    else
        mon_say('C', op == 2 ? "Emu68 counters" : "what runs under Emu68", NULL);
    emu68_text(&t, op);
    return c_text(l, &t);
}

static ULONG hexval(const char **p)
{
    ULONG v = 0;
    char c;

    while ((c = **p) && ((c >= '0' && c <= '9') || ((c | 32) >= 'a' && (c | 32) <= 'f'))) {
        v = v << 4 | (c <= '9' ? c - '0' : (c | 32) - 'a' + 10);
        (*p)++;
    }
    return v;
}

/* amigentd EMU68JIT "eb:value:mask,1e0:value:mask" (hex): set the fields from a
 * job's script, around a program; on anything but Emu68 it does nothing. */
static int emu68_cli(const char *spec)
{
    ULONG want[24], n = 0;
    const char *p = spec;

    if (!emu68_present()) {
        PutStr("amigentd: not Emu68, nothing changed\n");
        return RETURN_WARN;
    }
    while (*p && n < 8) {
        want[n * 3] = hexval(&p);
        if (*p != ':')
            break;
        p++;
        want[n * 3 + 1] = hexval(&p);
        if (*p != ':')
            break;
        p++;
        want[n * 3 + 2] = hexval(&p);
        n++;
        if (*p != ',')
            break;
        p++;
    }
    if (*p || !n) {
        PutStr("amigentd: EMU68JIT wants reg:value:mask,... in hex\n");
        return RETURN_ERROR;
    }
    emu68_write(want, n);
    return RETURN_OK;
}

#ifdef AMIGENT_APOLLO
/* What send() accepted. A full window is not an error: the caller pumps again. */
static BOOL audio_send_some(struct link *l, UBYTE *buf, ULONG *sent, ULONG len)
{
    struct Library *SocketBase = l->base;
    LONG n;

    if (*sent >= len)
        return TRUE;
    n = send(l->fd, buf + *sent, len - *sent, 0);
    if (n < 0 && Errno() == EWOULDBLOCK)
        return TRUE;
    if (n <= 0)
        return FALSE;
    *sent += (ULONG)n;
    net_out += (ULONG)n;
    return TRUE;
}

/* 1: a 10-byte command has arrived (the stream's stop). -1: the socket died. */
static int audio_incoming(struct link *l, UBYTE *acc, ULONG *got)
{
    struct Library *SocketBase = l->base;
    LONG n;

    if (*got >= 10)
        return 1;
    n = recv(l->fd, acc + *got, 10 - *got, 0);
    if (n == 0)
        return -1;
    if (n < 0)
        return Errno() == EWOULDBLOCK ? 0 : -1;
    *got += (ULONG)n;
    return *got >= 10 ? 1 : 0;
}

/* One look, then a vblank. Nothing is playing, or a stop is waiting for the
 * last bytes to leave. */
static BOOL audio_idle(ULONG *rate)
{
    if (SetSignal(0, 0) & SIGBREAKF_CTRL_C)
        return FALSE;
    if (rate)
        apollo_audio_pump(rate);
    Delay(1);
    return (SetSignal(0, 0) & SIGBREAKF_CTRL_C) == 0;
}

/* Copy while the mix is moving, and keep sending what is already copied.
 * Stopping every couple of seconds to send was a spurt of sound and then a
 * break of the same length. A full window does not wait: the bytes stay
 * queued and the next look tries again. Quiet for a moment means it stopped. */
static BOOL audio_push(struct link *l, UBYTE *out, ULONG *out_len, ULONG *out_sent, ULONG rate,
                       ULONG budget);

/* A few milliseconds, this task asleep. The port is this task's, so the
 * timer signals here. The device is the one the main task already opened.
 * Opening timer.device again from the music task is what stopped the daemon. */
static struct timerequest *yield_io(struct MsgPort **port)
{
    struct timerequest *io;

    *port = NULL;
    if (!timer_io)
        return NULL;
    if (!(*port = CreateMsgPort()))
        return NULL;
    if (!(io = (struct timerequest *)CreateIORequest(*port, sizeof(*io)))) {
        DeleteMsgPort(*port);
        *port = NULL;
        return NULL;
    }
    io->tr_node.io_Device = timer_io->tr_node.io_Device;
    io->tr_node.io_Unit = timer_io->tr_node.io_Unit;
    return io;
}

static void yield_close(struct MsgPort *port, struct timerequest *io)
{
    if (io)
        DeleteIORequest((struct IORequest *)io);
    if (port)
        DeleteMsgPort(port);
}

/* Asleep until one of wake arrives or us have passed, whichever is first; the
 * timer request is back when this returns. Without a timer, one vblank. */
static ULONG yield_wait(struct MsgPort *port, struct timerequest *io, ULONG us, ULONG wake)
{
    ULONG sigs;

    if (!io) {
        Delay(1);
        return SetSignal(0, wake) & wake;  /* taken, as Wait takes them */
    }
    io->tr_node.io_Command = TR_ADDREQUEST;
    io->tr_time.tv_secs = us / 1000000;
    io->tr_time.tv_micro = us % 1000000;
    SendIO((struct IORequest *)io);
    sigs = Wait((1UL << port->mp_SigBit) | wake);
    if (!CheckIO((struct IORequest *)io))
        AbortIO((struct IORequest *)io);
    WaitIO((struct IORequest *)io);
    SetSignal(0, 1UL << port->mp_SigBit);
    return sigs & wake;
}

/* TRUE when the wait finished. FALSE when stop arrived during it. */
static BOOL yield_us(struct MsgPort *port, struct timerequest *io, ULONG us)
{
    return (yield_wait(port, io, us, SIGBREAKF_CTRL_C) & SIGBREAKF_CTRL_C) == 0;
}

/* The TLS pump connects from this machine. A music socket from the PC does not. */
static BOOL peer_local(struct link *l)
{
    struct Library *SocketBase = l->base;
    struct sockaddr_in addr;
    LONG len = sizeof(addr);

    if (getpeername(l->fd, (struct sockaddr *)&addr, AMIGENT_SOCKLEN(&len)) != 0)
        return TRUE;
    return addr.sin_addr.s_addr == htonl(INADDR_LOOPBACK);
}

/* Between looks at the mix, as the plain path naps: a half lasts about 10 ms. */
#define AUDIO_LOOK_US 1000
/* At most this long for the pump to pass a batch on, one vblank. Then the
 * loop looks again; a session is never ended by it. */
#define AUDIO_PUMP_US 20000

static BOOL audio_follow(struct link *l, UBYTE *acc, ULONG *acc_n, ULONG *rate, ULONG *since,
                         UBYTE *out, ULONG *out_len, ULONG *out_sent)
{
    struct Task *me = FindTask(NULL);
    BYTE pri = me->tc_Node.ln_Pri;
    struct MsgPort *nap_port = NULL;
    struct timerequest *nap = NULL;
    ULONG look = now_ms(), click = look;
    BOOL plain = !peer_local(l);
    BOOL ok = TRUE;
    UBYTE heard = 0;

    /* Stay above the picture cipher and wait on the timer between looks.
     * Dropping to the bottom and giving the picture one turn let it keep
     * the CPU, and a pass went out only every couple of seconds. */
    nap = yield_io(&nap_port);
    audio_hold = 1;
    audio_task = me;
    SetTaskPri(me, 5);
    for (;;) {
        ULONG seq = apollo_audio_seq();
        ULONG now = 0, got;
        int stop;

        if (plain) {
            ULONG pending;
            int copied;

            apollo_audio_pump(rate);
            copied = apollo_audio_seq() != seq;
            pending = apollo_audio_pending();
            if (copied)
                heard = 1;
            if (pending >= 4) {
                if (!audio_push(l, out, out_len, out_sent, *rate, 4096)) {
                    ok = FALSE;
                    break;
                }
            }
            if (nap) {
                if (!yield_us(nap_port, nap, 1000)) {
                    ok = FALSE;
                    break;
                }
            } else
                Delay(1);
            now = now_ms();
            if (heard) {
                *since = now;
                heard = 0;
            }
            if (SetSignal(0, 0) & SIGBREAKF_CTRL_C) {
                ok = FALSE;
                break;
            }
            if (*since && (ULONG)(now - *since) > 600)
                break;
            if ((ULONG)(now - click) < 200)
                continue;
            stop = audio_incoming(l, acc, acc_n);
            if (stop) {
                if (stop < 0)
                    ok = FALSE;
                break;
            }
            click = now;
            continue;
        }
        apollo_audio_pump(rate);
        if (apollo_audio_seq() != seq)
            *since = now_ms();
        now = now_ms();
        if (apollo_audio_seq() == seq && (ULONG)(now - look) < 15) {
            if (!yield_us(nap_port, nap, AUDIO_LOOK_US)) {  /* asleep, not polling at 5 */
                ok = FALSE;
                break;
            }
            continue;
        }
        if (SetSignal(0, 0) & SIGBREAKF_CTRL_C) {
            ok = FALSE;
            break;
        }
        stop = audio_incoming(l, acc, acc_n);
        if (stop) {
            if (stop < 0)
                ok = FALSE;
            break;
        }
        if (*since && (ULONG)(now - *since) > 600)
            break;
        if (*out_len || apollo_audio_pending() >= 4) {
            if (!plain) {  /* armed first: the pump may pass this batch on at once */
                SetSignal(0, SIGBREAKF_CTRL_D);
                audio_wait = 1;
            }
            if (!audio_push(l, out, out_len, out_sent, *rate, 16384)) {
                ok = FALSE;
                break;
            }
            if (!plain) {
                /* The pump's CTRL_D, or AUDIO_PUMP_US: a pump that went with
                 * its client never signals, and the next look finds the
                 * socket closed. */
                SetTaskPri(me, 3);
                got = yield_wait(nap_port, nap, AUDIO_PUMP_US, SIGBREAKF_CTRL_C | SIGBREAKF_CTRL_D);
                audio_wait = 0;
                if (got & SIGBREAKF_CTRL_C) {
                    ok = FALSE;
                    break;
                }
            }
        }
        now = now_ms();
        if ((ULONG)(now - click) > 200) {
            if (plain && nap) {
                if (!yield_us(nap_port, nap, 3000)) {
                    ok = FALSE;
                    break;
                }
            } else {
                SetTaskPri(me, 3);
                Delay(1);
            }
            click = now_ms();
            now = click;
        }
        look = now_ms();
        SetTaskPri(me, 5);
    }
    yield_close(nap_port, nap);
    audio_wait = 0;
    audio_task = NULL;
    audio_hold = 0;
    SetTaskPri(me, pri);
    return ok;
}

/* What is already queued, up to a few halves. More than that in one wake
 * would sit on the picture's socket. A full window stops the burst. */
static BOOL audio_push(struct link *l, UBYTE *out, ULONG *out_len, ULONG *out_sent, ULONG rate,
                       ULONG budget)
{
    LONG n;

    for (;;) {
        if (*out_sent < *out_len) {
            ULONG before = *out_sent;

            if (!audio_send_some(l, out, out_sent, *out_len))
                return FALSE;
            if (*out_sent == before)
                return TRUE;
            if (*out_sent >= *out_len)
                *out_len = *out_sent = 0;
            continue;
        }
        if (budget < 4 || apollo_audio_pending() < 4)
            return TRUE;
        n = apollo_audio_take(out + 8, 4096);
        if (n < 4)
            return TRUE;
        be32(out, rate);
        be32(out + 4, (ULONG)n);
        *out_len = 8 + (ULONG)n;
        *out_sent = 0;
        budget = (ULONG)n >= budget ? 0 : budget - (ULONG)n;
    }
}

/* Everything copied during the tone. A full window waits one vblank and
 * tries again, so a slow reader does not throw the rest away. */
static BOOL audio_drain(struct link *l, UBYTE *out, ULONG *out_len, ULONG *out_sent, ULONG rate)
{
    ULONG stalls = 0;

    for (;;) {
        ULONG pending = apollo_audio_pending();
        ULONG sent = *out_sent;

        if (!audio_push(l, out, out_len, out_sent, rate, 16384))
            return FALSE;
        if (!*out_len && apollo_audio_pending() < 4)
            return TRUE;
        if (*out_sent == sent && apollo_audio_pending() == pending) {
            if (++stalls > 80)
                return TRUE;
            if (!audio_idle(NULL))
                return FALSE;
        } else
            stalls = 0;
    }
}

/* AUDIO with arg 1. Bytes follow the status byte until arg 2 arrives:
 * u32 rate, u32 length, then that many s16le bytes. Length 0 is a keepalive.
 * Length 0xffffffff ends the stream. The screen connection is not involved.
 * Each finished half is sent once, in the order the DAC played it. */
static BOOL c_audio_stream(struct link *l)
{
    UBYTE out[8 + 4096], acc[10];
    ULONG out_len = 0, out_sent = 0, acc_n = 0, rate = 0, spins = 0, since = 0;
    BOOL ok = TRUE;

    if (!apollo_audio_claim())
        return c_fail(l, 1, "audio is already streaming");
    if (!l_send(l, "\0", 1, IO_SECONDS)) {
        apollo_audio_release();
        return FALSE;
    }
    while (ok) {
        int stop;
        ULONG seq;

        stop = audio_incoming(l, acc, &acc_n);
        if (stop < 0) {
            ok = FALSE;
            break;
        }
        if (stop > 0) {
            ULONG stalls = 0;

            while (ok && out_sent < out_len) {
                ULONG before = out_sent;

                ok = audio_send_some(l, out, &out_sent, out_len);
                if (ok && out_sent == before) {
                    if (++stalls > 50) {
                        ok = FALSE;
                        break;
                    }
                    if (!audio_idle(NULL))
                        ok = FALSE;
                }
            }
            if (ok) {
                be32(out, 0);
                be32(out + 4, 0xFFFFFFFFUL);
                ok = l_send(l, out, 8, IO_SECONDS);
            }
            break;
        }
        seq = apollo_audio_seq();
        if (!since) {
            ULONG burst = 0;

            if (SetSignal(0, 0) & SIGBREAKF_CTRL_C) {
                ok = FALSE;
                break;
            }
            while (burst < 4000 && apollo_audio_seq() == seq) {
                apollo_audio_pump(&rate);
                burst++;
            }
            if (apollo_audio_seq() != seq)
                since = now_ms();
            else {
                if (++spins >= 10) {
                    be32(out, rate);
                    be32(out + 4, 0);
                    out_len = 8;
                    out_sent = 0;
                    spins = 0;
                    ok = audio_send_some(l, out, &out_sent, out_len);
                    if (out_sent >= out_len)
                        out_len = out_sent = 0;
                }
                if (ok && !audio_idle(NULL))
                    ok = FALSE;
                continue;
            }
        }
        spins = 0;
        if (!audio_follow(l, acc, &acc_n, &rate, &since, out, &out_len, &out_sent))
            ok = FALSE;
        if (ok && !audio_drain(l, out, &out_len, &out_sent, rate))
            ok = FALSE;
        if (since && (ULONG)(now_ms() - since) > 300) {
            since = 0;
            apollo_audio_breathe();
        }
    }
    apollo_audio_release();
    return ok;
}

/* AUDIO is its own answer, so a frame on the screen connection is not held up.
 * Nothing is read until a client sends the command. */
static BOOL c_audio(struct link *l, UWORD ms)
{
    UBYTE *buf, head[9];
    ULONG rate = 48000;
    LONG n;
    BOOL ok;

    if (!(buf = AllocVec(48000, MEMF_ANY)))
        return c_fault(l, ERROR_NO_FREE_STORE);
    n = apollo_audio(buf, 48000, &rate, ms);
    if (n < 0)
        n = 0;
    head[0] = 0;
    be32(head + 1, rate);
    be32(head + 5, (ULONG)n);
    ok = l_send(l, head, 9, IO_SECONDS) && (n == 0 || l_send(l, buf, n, IO_SECONDS));
    FreeVec(buf);
    return ok;
}
#endif

/* ---- disk helpers (pure C; tests/test_disk_c.py builds them on the PC) --- */

#define DISK_RAW_MAX (1024UL * 1024)  /* RAWREAD: most bytes at once */
#define DISK_GROUPS_MAX 16384UL  /* BLOCKSUM: most groups at once, 128 KB of sums */
#define DISK_GROUP_MIN 512UL
#define DISK_GROUP_MAX (1024UL * 1024)
#define DISK_4G 0x100000000ULL
#define DISK_READ32 1  /* CMD_READ: the whole piece lies below 4 GB */
#define DISK_READ_NSD 2  /* NSCMD_TD_READ64 */
#define DISK_READ_TD64 3  /* TD_READ64 */

/* The zlib CRC-32, carried on from crc (0 to start). */
static ULONG disk_crc32(ULONG crc, const UBYTE *p, ULONG n)
{
    crc = ~crc;
    while (n--)
        crc = crc_table[(crc ^ *p++) & 0xFF] ^ (crc >> 8);
    return ~crc;
}

/* Adler-32, carried on from adler (1 to start). */
static ULONG disk_adler32(ULONG adler, const UBYTE *p, ULONG n)
{
    ULONG a = adler & 0xFFFF, b = adler >> 16, k;

    while (n > 0) {
        k = n < 5552 ? n : 5552;  /* the most bytes before b can overflow */
        n -= k;
        while (k--) {
            a += *p++;
            b += a;
        }
        a %= 65521UL;
        b %= 65521UL;
    }
    return b << 16 | a;
}

/* The 8 bytes a piece carries: CRC-32, then Adler-32, both big-endian. */
static void disk_sum(const UBYTE *p, ULONG n, UBYTE *out)
{
    ULONG c = disk_crc32(0, p, n), a = disk_adler32(1, p, n);

    out[0] = (UBYTE)(c >> 24);
    out[1] = (UBYTE)(c >> 16);
    out[2] = (UBYTE)(c >> 8);
    out[3] = (UBYTE)c;
    out[4] = (UBYTE)(a >> 24);
    out[5] = (UBYTE)(a >> 16);
    out[6] = (UBYTE)(a >> 8);
    out[7] = (UBYTE)a;
}

/* "<offset hex> <length hex> <device>", as RAWREAD and BLOCKSUM send it.
 * FALSE for anything else; the device name stays in s. */
static BOOL disk_parse(const char *s, unsigned long long *offset, unsigned long long *length,
                       const char **device)
{
    LONG field, digits, d, n;
    unsigned long long v;

    for (field = 0; field < 2; field++) {
        v = 0;
        digits = 0;
        while (*s && *s != ' ') {
            if (*s >= '0' && *s <= '9')
                d = *s - '0';
            else if ((*s | 0x20) >= 'a' && (*s | 0x20) <= 'f')
                d = (*s | 0x20) - 'a' + 10;
            else
                return FALSE;
            if (++digits > 16)
                return FALSE;
            v = v << 4 | (unsigned long long)d;
            s++;
        }
        if (!digits || *s != ' ')
            return FALSE;
        s++;
        if (field == 0)
            *offset = v;
        else
            *length = v;
    }
    for (n = 0; s[n]; n++)
        if ((UBYTE)s[n] < 32 || n >= 63)
            return FALSE;
    if (!n)
        return FALSE;
    *device = s;
    return TRUE;
}

/* Bytes in the next transfer: no more than MaxTransfer (whole sectors, at
 * least one), and never across the 4 GB line, so everything below it goes
 * with plain CMD_READ, which every driver knows. */
static ULONG disk_piece(unsigned long long at, ULONG left, ULONG max_transfer, ULONG sector)
{
    ULONG n = left;

    if (max_transfer < sector)
        max_transfer = sector;
    max_transfer -= max_transfer % sector;
    if (n > max_transfer)
        n = max_transfer;
    if (at < DISK_4G && at + n > DISK_4G)
        n = (ULONG)(DISK_4G - at);
    return n;
}

/* Which command reads n bytes at at. */
static LONG disk_how(unsigned long long at, ULONG n, BOOL nsd64)
{
    if (at + n <= DISK_4G)
        return DISK_READ32;
    return nsd64 ? DISK_READ_NSD : DISK_READ_TD64;
}

/* A buffer at addr of n bytes is one the controller can reach: no address bit
 * outside mask, and the low bits of mask (alignment) clear at the start. */
static BOOL disk_reachable(ULONG addr, ULONG n, ULONG mask)
{
    ULONG high = ~mask & ~0xFUL;

    if (!n)
        return TRUE;
    return !(addr & ~mask) && !((addr + n - 1) & high);
}

/* ---- disk commands: DEVICES, RAWREAD, BLOCKSUM, only with ALLOWDISKS ----- */

/* No DOS file calls here, so no file helper (see FILEWAIT): DEVICES walks the
 * DosList with LockDosList and reads what is there, RAWREAD and BLOCKSUM talk
 * to the exec device with DoIO, not with DOS packets to a handler. A device
 * that never answers a DoIO still holds its channel; that is why none of the
 * three is taken on the spare channel (looks_only). */

/* Nothing here writes: no device is ever sent CMD_WRITE, TD_FORMAT or the
 * like, only reads, the geometry and NSD's query. A device has no read-only
 * open; that no write command exists in this code is the guarantee. */

#ifndef TD_READ64
#define TD_READ64 24
#endif
#ifndef NSCMD_DEVICEQUERY
#define NSCMD_DEVICEQUERY 0x4000
#endif
#ifndef NSCMD_TD_READ64
#define NSCMD_TD_READ64 0xC000
#endif
#ifndef IOERR_NOCMD
#define IOERR_NOCMD (-3)
#endif
#ifndef MEMF_24BITDMA
#define MEMF_24BITDMA (1L << 9)
#endif
#define DISK_SHORT 1000  /* not a device error: the device read less than asked */
#define DISK_DOSDEVS 48
#define DISK_UNITS 64

struct disk_query {  /* NSDeviceQueryResult */
    ULONG format, size;
    UWORD type, subtype;
    UWORD *commands;
};

struct disk {
    struct MsgPort *port;
    struct IOExtTD *io;
    BOOL open, floppy, nsd64;
    LONG open_error;
    struct DriveGeometry geo;
    BOOL geo_ok;
    LONG geo_error;
    ULONG sector, open_flags, memtype, mask, max_transfer;
};

/* The startup message of a DOS device that has one, checked before use:
 * handlers such as CON: keep a number or a string there. */
static struct FileSysStartupMsg *disk_fssm(struct DosList *dl)
{
    ULONG s = (ULONG)dl->dol_misc.dol_handler.dol_Startup;
    struct FileSysStartupMsg *m;
    struct DosEnvec *e;
    UBYTE *name;

    if (dl->dol_Type != DLT_DEVICE || s <= 64 || (s & 0xC0000000UL))
        return NULL;
    m = BADDR(s);
    if (!TypeOfMem(m) || !m->fssm_Device || !m->fssm_Environ)
        return NULL;
    name = BADDR(m->fssm_Device);
    e = BADDR(m->fssm_Environ);
    if (((ULONG)m->fssm_Device & 0xC0000000UL) || ((ULONG)m->fssm_Environ & 0xC0000000UL) ||
        !TypeOfMem(name) || !TypeOfMem(e))
        return NULL;
    if (!name[0] || name[0] > 63 || e->de_TableSize < DE_UPPERCYL || e->de_TableSize > 64)
        return NULL;
    return m;
}

static ULONG disk_env(struct DosEnvec *e, LONG i)
{
    return (LONG)e->de_TableSize >= i ? ((ULONG *)e)[i] : 0;
}

/* A BSTR's length without the NUL that many mount entries count in, as
 * "uaehf.device" stored with length 13. */
static LONG disk_blen(const UBYTE *bname)
{
    LONG n = bname[0];

    return n && !bname[n] ? n - 1 : n;
}

static BOOL disk_same(const UBYTE *bname, const char *device)
{
    LONG n = disk_blen(bname);

    return (LONG)strlen(device) == n && !strncmp((const char *)bname + 1, device, n);
}

/* Open flags, buffer memory, Mask and MaxTransfer from the first DOS device on
 * this unit; careful values without one. */
static void disk_params(struct disk *d, const char *device, ULONG unit)
{
    struct DosList *dl;
    struct FileSysStartupMsg *m;
    struct DosEnvec *e;

    d->open_flags = 0;
    d->memtype = MEMF_PUBLIC;
    d->mask = 0xFFFFFFFEUL;
    d->max_transfer = 0xFE00;  /* what old drivers manage */
    dl = LockDosList(LDF_DEVICES | LDF_READ);
    while ((dl = NextDosEntry(dl, LDF_DEVICES))) {
        if (!(m = disk_fssm(dl)) || m->fssm_Unit != unit || !disk_same(BADDR(m->fssm_Device), device))
            continue;
        e = BADDR(m->fssm_Environ);
        d->open_flags = m->fssm_Flags;
        if (e->de_TableSize >= DE_MEMBUFTYPE)
            d->memtype = (e->de_BufMemType & (MEMF_PUBLIC | MEMF_CHIP | MEMF_FAST | MEMF_24BITDMA))
                         | MEMF_PUBLIC;
        if (e->de_TableSize >= DE_MAXTRANSFER && e->de_MaxTransfer >= 512)
            d->max_transfer = e->de_MaxTransfer;
        if (e->de_TableSize >= DE_MASK && e->de_Mask)
            d->mask = e->de_Mask;
        break;
    }
    UnLockDosList(LDF_DEVICES | LDF_READ);
}

static void disk_close(struct disk *d)
{
    if (d->open) {
        if (d->floppy) {  /* trackdisk leaves the motor running otherwise */
            d->io->iotd_Req.io_Command = TD_MOTOR;
            d->io->iotd_Req.io_Length = 0;
            DoIO((struct IORequest *)d->io);
        }
        CloseDevice((struct IORequest *)d->io);
    }
    if (d->io)
        DeleteIORequest((struct IORequest *)d->io);
    if (d->port)
        DeleteMsgPort(d->port);
    d->io = NULL;
    d->port = NULL;
    d->open = FALSE;
}

static BOOL disk_open(struct disk *d, const char *device, ULONG unit)
{
    struct disk_query q;
    struct IOStdReq *io;
    UWORD *c;

    memset(d, 0, sizeof(*d));
    disk_params(d, device, unit);
    d->floppy = !strcmp(device, "trackdisk.device");
    if (!(d->port = CreateMsgPort()) ||
        !(d->io = (struct IOExtTD *)CreateIORequest(d->port, sizeof(struct IOExtTD)))) {
        d->open_error = ERROR_NO_FREE_STORE;
        disk_close(d);
        return FALSE;
    }
    if ((d->open_error = OpenDevice((STRPTR)device, unit, (struct IORequest *)d->io, d->open_flags))) {
        disk_close(d);
        return FALSE;
    }
    d->open = TRUE;
    io = &d->io->iotd_Req;
    io->io_Command = TD_GETGEOMETRY;
    io->io_Data = &d->geo;
    io->io_Length = sizeof(d->geo);
    io->io_Flags = 0;
    d->geo_error = DoIO((struct IORequest *)d->io);
    d->geo_ok = !d->geo_error && d->geo.dg_SectorSize >= 256 &&
                d->geo.dg_SectorSize <= 32768 && !(d->geo.dg_SectorSize & 255);
    d->sector = d->geo_ok ? d->geo.dg_SectorSize : 512;
    memset(&q, 0, sizeof(q));
    io->io_Command = NSCMD_DEVICEQUERY;
    io->io_Data = &q;
    io->io_Length = sizeof(q);
    io->io_Actual = 0;
    if (!DoIO((struct IORequest *)d->io) && io->io_Actual >= 16 && q.size >= 16 && q.commands &&
        TypeOfMem(q.commands))
        for (c = q.commands; *c && c - q.commands < 256; c++)
            if (*c == NSCMD_TD_READ64)
                d->nsd64 = TRUE;
    return TRUE;
}

/* Memory the controller reaches: the DOS device's buffer type first, then
 * 24-bit DMA memory, then Chip RAM. */
static UBYTE *disk_alloc(struct disk *d, ULONG n)
{
    ULONG types[3];
    UBYTE *p;
    LONG i;

    types[0] = d->memtype;
    types[1] = MEMF_PUBLIC | MEMF_24BITDMA;
    types[2] = MEMF_PUBLIC | MEMF_CHIP;
    for (i = 0; i < 3; i++) {
        if (!(p = AllocMem(n, types[i])))
            continue;
        if (disk_reachable((ULONG)p, n, d->mask))
            return p;
        FreeMem(p, n);
    }
    return NULL;
}

/* n bytes at at into buf: 0, a device error, or DISK_SHORT; *where is the
 * offset of the transfer that failed. */
static LONG disk_read(struct disk *d, unsigned long long at, UBYTE *buf, ULONG n,
                      unsigned long long *where)
{
    struct IOStdReq *io = &d->io->iotd_Req;
    ULONG piece;
    LONG how;

    while (n > 0) {
        piece = disk_piece(at, n, d->max_transfer, d->sector);
        how = disk_how(at, piece, d->nsd64);
        io->io_Command = how == DISK_READ32 ? CMD_READ : how == DISK_READ_NSD ? NSCMD_TD_READ64 : TD_READ64;
        io->io_Data = buf;
        io->io_Length = piece;
        io->io_Offset = (ULONG)at;
        io->io_Actual = how == DISK_READ32 ? 0 : (ULONG)(at >> 32);
        io->io_Flags = 0;
        *where = at;
        if (DoIO((struct IORequest *)d->io))
            return io->io_Error;
        if (io->io_Actual != piece)
            return DISK_SHORT;
        at += piece;
        buf += piece;
        n -= piece;
    }
    return 0;
}

static void disk_hex64(char *p, unsigned long long v)
{
    LONG i;

    for (i = 60; i >= 0; i -= 4)
        *p++ = "0123456789abcdef"[(ULONG)(v >> i) & 15];
    *p = 0;
}

/* The text for a failed read, at byte offset at. */
static BOOL disk_fail(struct link *l, const char *device, LONG err, unsigned long long at)
{
    char msg[160];

    if (err == IOERR_NOCMD && at >= DISK_4G) {
        strcpy(msg, "the driver of ");
        strncat(msg, device, 63);
        strcat(msg, " cannot read past 4 GB (neither NSD nor TD64)");
    } else {
        strcpy(msg, err == DISK_SHORT ? "the device read less than asked" : "device error ");
        if (err < 0)
            strcat(msg, "-");
        if (err != DISK_SHORT)
            dec(msg + strlen(msg), (ULONG)(err < 0 ? -err : err));
        strcat(msg, " near byte $");
        disk_hex64(msg + strlen(msg), at);
    }
    return c_fail(l, 1, msg);
}

static BOOL disk_open_fail(struct link *l, struct disk *d, const char *device, ULONG unit)
{
    char msg[160];

    strcpy(msg, "cannot open ");
    strncat(msg, device, 63);
    strcat(msg, " unit ");
    dec(msg + strlen(msg), unit);
    strcat(msg, d->open_error < 0 ? ", error -" : ", error ");
    dec(msg + strlen(msg), (ULONG)(d->open_error < 0 ? -d->open_error : d->open_error));
    return c_fail(l, 1, msg);
}

static const char disk_off[] = "reading disks is off; start amigentd with ALLOWDISKS to allow it";

/* The data part of an answer: as it is, or packed after COMPRESS. */
static BOOL disk_send(struct link *l, const UBYTE *data, ULONG n)
{
    UBYTE head[5];

    head[0] = 0;
    be32(head + 1, n);
    return l_send(l, head, 5, IO_SECONDS) &&
           (l->zp ? z_send(l, data, n) : l_send(l, data, n, IO_SECONDS));
}

/* RAWREAD: name "<offset hex> <length hex> <device>", y unit. The answer: the
 * bytes, then their CRC-32 and Adler-32 as the Amiga saw them. */
static BOOL c_rawread(struct link *l, UWORD len, UWORD unit)
{
    struct disk d;
    unsigned long long at, n, where = 0;
    const char *device;
    UBYTE *buf, sum[8];
    LONG err, old;
    BOOL alive;
    char *name = c_name(l, len, &alive);

    if (!name)
        return alive ? c_fault(l, ERROR_NO_FREE_STORE) : FALSE;
    if (!allow_disks) {
        FreeVec(name);
        return c_fail(l, 1, disk_off);
    }
    if (!disk_parse(name, &at, &n, &device) || n == 0 || n > DISK_RAW_MAX) {
        FreeVec(name);
        return c_fail(l, 1, "RAWREAD wants offset, length (1 byte to 1 MB) and a device");
    }
    mon_say('C', "read disk blocks", device);
    if (!disk_open(&d, device, unit)) {
        alive = disk_open_fail(l, &d, device, unit);
        FreeVec(name);
        return alive;
    }
    if (at % d.sector || n % d.sector) {
        disk_close(&d);
        FreeVec(name);
        return c_fail(l, 1, "offset and length must be whole blocks of the device");
    }
    if (!(buf = disk_alloc(&d, (ULONG)n))) {
        disk_close(&d);
        FreeVec(name);
        return c_fault(l, ERROR_NO_FREE_STORE);
    }
    old = SetTaskPri(FindTask(NULL), -1);  /* every program at normal priority goes first */
    err = disk_read(&d, at, buf, (ULONG)n, &where);
    disk_close(&d);
    if (!err) {
        crc_init();
        disk_sum(buf, (ULONG)n, sum);
    }
    SetTaskPri(FindTask(NULL), old);
    if (err)
        alive = disk_fail(l, device, err, where);
    else
        alive = disk_send(l, buf, (ULONG)n) && l_send(l, sum, 8, IO_SECONDS);
    FreeMem(buf, (ULONG)n);
    FreeVec(name);
    return alive;
}

/* BLOCKSUM: name as RAWREAD, y unit, w:h the group size. For each group of
 * the range (the last one may be short) its CRC-32 and Adler-32: 8 bytes. */
static BOOL c_blocksum(struct link *l, UWORD len, UWORD unit, ULONG group)
{
    struct disk d;
    unsigned long long at, n, where = 0;
    ULONG count, i, size;
    const char *device;
    UBYTE *buf, *sums;
    LONG err = 0, old;
    BOOL alive, stopped = FALSE;
    char *name = c_name(l, len, &alive);

    if (!name)
        return alive ? c_fault(l, ERROR_NO_FREE_STORE) : FALSE;
    if (!allow_disks) {
        FreeVec(name);
        return c_fail(l, 1, disk_off);
    }
    if (!disk_parse(name, &at, &n, &device) || n == 0 || group < DISK_GROUP_MIN ||
        group > DISK_GROUP_MAX || n > (unsigned long long)DISK_GROUPS_MAX * group) {
        FreeVec(name);
        return c_fail(l, 1, "BLOCKSUM wants offset, length, a device, a group of 512 bytes to 1 MB "
                            "and 16384 groups at most");
    }
    count = (ULONG)((n + group - 1) / group);
    mon_say('C', "checksum disk blocks", device);
    if (!disk_open(&d, device, unit)) {
        alive = disk_open_fail(l, &d, device, unit);
        FreeVec(name);
        return alive;
    }
    if (at % d.sector || n % d.sector || group % d.sector) {
        disk_close(&d);
        FreeVec(name);
        return c_fail(l, 1, "offset, length and group must be whole blocks of the device");
    }
    buf = disk_alloc(&d, group);
    sums = AllocVec(count * 8, MEMF_ANY);
    if (!buf || !sums) {
        if (buf)
            FreeMem(buf, group);
        FreeVec(sums);
        disk_close(&d);
        FreeVec(name);
        return c_fault(l, ERROR_NO_FREE_STORE);
    }
    crc_init();
    old = SetTaskPri(FindTask(NULL), -1);
    for (i = 0; i < count && !err; i++) {
        size = (ULONG)(n - (unsigned long long)i * group < group ? n - (unsigned long long)i * group : group);
        if (SetSignal(0, 0) & SIGBREAKF_CTRL_C) {  /* amigentd is quitting */
            stopped = TRUE;
            break;
        }
        if (!(err = disk_read(&d, at + (unsigned long long)i * group, buf, size, &where)))
            disk_sum(buf, size, sums + i * 8);
    }
    SetTaskPri(FindTask(NULL), old);
    disk_close(&d);
    FreeMem(buf, group);
    if (stopped)
        alive = FALSE;
    else if (err)
        alive = disk_fail(l, device, err, where);
    else
        alive = disk_send(l, sums, count * 8);
    FreeVec(sums);
    FreeVec(name);
    return alive;
}

struct disk_dos {
    char name[32], device[64];
    ULONG unit, flags, env[DE_BOOTBLOCKS + 1];
    BOOL started;
};

struct disk_unit {
    const char *device;
    ULONG unit;
};

static void disk_unit_add(struct disk_unit *u, LONG *n, const char *device, ULONG unit)
{
    LONG i;

    for (i = 0; i < *n; i++)
        if (u[i].unit == unit && !strcmp(u[i].device, device))
            return;
    if (*n < DISK_UNITS) {
        u[*n].device = device;
        u[*n].unit = unit;
        (*n)++;
    }
}

/* DEVICES: P lines for the DOS devices with a disk behind them, then a D line
 * per unit (or an E line when it does not open). arg bit 0: also try units
 * 0 to 7 of every device seen, for disks nothing is mounted from. */
static BOOL c_devices(struct link *l, UBYTE arg)
{
    struct text t = {0};
    struct disk_dos *dd;
    struct disk_unit units[DISK_UNITS];
    struct DosList *dl;
    struct FileSysStartupMsg *m;
    struct DosEnvec *e;
    struct disk d;
    UBYTE *s;
    LONG n = 0, nu = 0, i, k, old;

    if (!allow_disks)
        return c_fail(l, 1, disk_off);
    if (!(dd = AllocVec(sizeof(*dd) * DISK_DOSDEVS, MEMF_CLEAR)))
        return c_fault(l, ERROR_NO_FREE_STORE);
    mon_say('C', "disks and partitions", NULL);
    /* Copied under the lock, no handler is asked: that could hang. */
    dl = LockDosList(LDF_DEVICES | LDF_READ);
    while ((dl = NextDosEntry(dl, LDF_DEVICES)) && n < DISK_DOSDEVS) {
        if (!(m = disk_fssm(dl)))
            continue;
        memset(&dd[n], 0, sizeof(dd[n]));
        s = BADDR(dl->dol_Name);
        if (!s || !TypeOfMem(s) || !s[0])
            continue;
        k = s[0] < 31 ? s[0] : 31;
        memcpy(dd[n].name, s + 1, k);
        s = BADDR(m->fssm_Device);
        k = disk_blen(s);
        memcpy(dd[n].device, s + 1, k);
        dd[n].device[k] = 0;
        if ((LONG)strlen(dd[n].device) != k)  /* a BSTR with a NUL inside it */
            continue;
        dd[n].unit = m->fssm_Unit;
        dd[n].flags = m->fssm_Flags;
        e = BADDR(m->fssm_Environ);
        for (i = 0; i <= DE_BOOTBLOCKS; i++)
            dd[n].env[i] = disk_env(e, i);
        if (dd[n].env[0] > DE_BOOTBLOCKS)
            dd[n].env[0] = DE_BOOTBLOCKS;
        dd[n].started = dl->dol_Task != NULL;
        n++;
    }
    UnLockDosList(LDF_DEVICES | LDF_READ);
    for (i = 0; i < n; i++) {
        t_chr(&t, 'P');
        t_tab(&t);
        t_str(&t, (const UBYTE *)dd[i].name, FALSE);
        t_tab(&t);
        t_str(&t, (const UBYTE *)dd[i].device, FALSE);
        t_tab(&t);
        t_num(&t, dd[i].unit);
        t_tab(&t);
        t_hex(&t, dd[i].flags);
        t_tab(&t);
        t_num(&t, dd[i].started);
        t_tab(&t);
        for (k = 0; k <= (LONG)dd[i].env[0]; k++) {
            if (k)
                t_chr(&t, ' ');
            t_hex(&t, dd[i].env[k]);
        }
        t_chr(&t, '\n');
        disk_unit_add(units, &nu, dd[i].device, dd[i].unit);
    }
    if (arg & 1)
        for (i = 0, k = nu; i < k; i++) {
            LONG u;
            for (u = 0; u < (strcmp(units[i].device, "trackdisk.device") ? 8 : 4); u++)
                disk_unit_add(units, &nu, units[i].device, u);
        }
    old = SetTaskPri(FindTask(NULL), -1);
    for (i = 0; i < nu; i++) {
        BOOL ok = disk_open(&d, units[i].device, units[i].unit);

        t_chr(&t, ok ? 'D' : 'E');
        t_tab(&t);
        t_str(&t, (const UBYTE *)units[i].device, FALSE);
        t_tab(&t);
        t_num(&t, units[i].unit);
        t_tab(&t);
        if (!ok) {
            t_num(&t, d.open_error);
            t_chr(&t, '\n');
            continue;
        }
        t_num(&t, d.geo_ok ? 0 : d.geo_error ? d.geo_error : -1);
        t_tab(&t);
        t_hex(&t, d.sector);
        t_tab(&t);
        t_hex(&t, d.geo_ok ? d.geo.dg_TotalSectors : 0);
        t_tab(&t);
        t_hex(&t, d.geo_ok ? d.geo.dg_Cylinders : 0);
        t_tab(&t);
        t_hex(&t, d.geo_ok ? d.geo.dg_Heads : 0);
        t_tab(&t);
        t_hex(&t, d.geo_ok ? d.geo.dg_TrackSectors : 0);
        t_tab(&t);
        t_hex(&t, d.geo_ok ? d.geo.dg_DeviceType : 0);
        t_tab(&t);
        t_hex(&t, d.geo_ok ? d.geo.dg_Flags : 0);
        t_tab(&t);
        t_num(&t, d.nsd64);
        t_tab(&t);
        t_hex(&t, d.max_transfer);
        t_tab(&t);
        t_hex(&t, d.mask);
        t_tab(&t);
        t_hex(&t, d.memtype);
        t_chr(&t, '\n');
        disk_close(&d);
    }
    SetTaskPri(FindTask(NULL), old);
    FreeVec(dd);
    return c_text(l, &t);
}

/* ---- turns: the glue ---------------------------------------------------- */

static BOOL is_word(const UBYTE *s, const char *w);
static void t_line(struct text *t, const char *key, LONG v);

static char scr_who[TURN_NAME + 1];  /* the screen client's name from HANDS */
static UBYTE scr_kind;
static char hands_key[64] = "ctrl alt h";  /* HANDSKEY, NONE for none */
static LONG cx_pri;  /* CX_PRIORITY */

/* May this connection change something now? 0, or TURN_REFUSED and why. */
static LONG turn_gate(const char *who, UBYTE kind, char *msg, LONG n)
{
    LONG r;

    Forbid();
    r = turn_check(who, kind, now_ms(), msg, n);
    Permit();
    return r;
}

/* Commands on a channel that change something and so wait for their turn. */
static BOOL acts(const UBYTE *c)
{
    switch (c[0]) {
    case CMD_EXEC: case CMD_WRITE_FILE: case CMD_DELETE: case CMD_RENAME: case CMD_MAKEDIR:
    case CMD_POKE: case CMD_TASKCTL: case CMD_DRAG: case CMD_APPEND_AT: case CMD_PUBLISH:
        return TRUE;
    case CMD_TRACE:
        return c[1] == 1 || c[1] == 3;
    case CMD_EMU68:
        return c[1] == 1;
    }
    return FALSE;
}

/* A refused request's payload goes, so the next one lines up. */
static BOOL skip_payload(struct link *l, const UBYTE *c)
{
    UWORD x = c[2] << 8 | c[3], y = c[4] << 8 | c[5];
    ULONG wh = (ULONG)(c[6] << 8 | c[7]) << 16 | (c[8] << 8 | c[9]);
    ULONG n = x;

    switch (c[0]) {
    case CMD_EXEC: case CMD_RENAME: case CMD_PUBLISH: n += y; break;
    case CMD_WRITE_FILE: case CMD_POKE: case CMD_PUT: n += wh; break;
    case CMD_PAUSE: case CMD_CPU: case CMD_QUIET: n = 0; break;
    case CMD_APPEND_AT:
        if (c[1] & 2) {  /* packed: the path, then its own length of the stream */
            UBYTE head[2];

            return l_skip(l, x, IO_SECONDS) && l_recv(l, head, 2, IO_SECONDS) &&
                   l_skip(l, (UWORD)(head[0] << 8 | head[1]), IO_SECONDS);
        }
        n += y;
        break;
    }
    return !n || l_skip(l, n, IO_SECONDS);
}

static void cx_wake(void);

static void set_hands_off(BOOL on, const char *by)
{
    char line[NOTICE_TEXT + 1];

    Forbid();
    hands_off = on;
    Permit();
    if (!on && strcmp(by, "Exchange") != 0)
        cx_wake();  /* made inactive in Exchange, let go elsewhere: Exchange shows it active again */
    mon_say('C', on ? "hands off by" : "hands on again by", by);
    if (!on) {
        strcpy(line, "The AI agents may go on.");
    } else {
        strcpy(line, "Hands off: the AI agents wait. ");
        if (strcmp(by, "Exchange") == 0)
            strcat(line, "Make Amigent active in Exchange to go on.");
        else if (hands_key[0]) {
            strncat(line, hands_key, 30);
            strcat(line, " lets them go on.");
        } else
            strcat(line, "ARexx HANDSON lets them go on.");
    }
    notice_push(line, strlen(line));
}

/* "name<tab>kind<tab>why": kind A agent (the default), P person, S script. */
static void hands_parse(char *payload, char **name, UBYTE *kind, char **why)
{
    char *p;

    *name = payload;
    *kind = 'A';
    *why = "";
    if ((p = strchr(payload, '\t'))) {
        *p++ = 0;
        if (*p == 'P' || *p == 'S' || *p == 'A')
            *kind = *p;
        if ((p = strchr(p, '\t')))
            *why = p + 1;
    }
}

/* The answer to every HANDS: who has the turn, the line, hands off, the person. */
static void turn_report(struct text *t, const char *who, LONG status, const char *msg)
{
    ULONG now;
    LONG i, place;

    Forbid();
    now = now_ms();  /* inside: the input handler may set person_ms just before */
    turn_expire(now);
    place = who[0] ? turn_place(who) : 0;
    t_str(t, (const UBYTE *)"you", FALSE);
    t_tab(t);
    t_str(t, (const UBYTE *)who, FALSE);
    t_tab(t);
    t_str(t, (const UBYTE *)(turn_held && who[0] && turn_same(turn_holder.name, who) ? "turn" :
                             place ? "line" : status ? "busy" : "free"), FALSE);
    t_tab(t);
    t_num(t, place);
    t_tab(t);
    t_str(t, (const UBYTE *)msg, FALSE);
    t_chr(t, '\n');
    if (turn_held) {
        t_str(t, (const UBYTE *)"turn", FALSE);
        t_tab(t);
        t_str(t, (const UBYTE *)turn_holder.name, FALSE);
        t_tab(t);
        t_chr(t, turn_holder.kind ? turn_holder.kind : '-');
        t_tab(t);
        t_num(t, turn_holder.prio);
        t_tab(t);
        t_num(t, (turn_until - now + 999) / 1000);
        t_tab(t);
        t_num(t, (now - turn_holder.since) / 1000);
        t_tab(t);
        t_str(t, (const UBYTE *)turn_why, FALSE);
        t_chr(t, '\n');
    }
    for (i = 0; i < turn_waiting; i++) {
        t_str(t, (const UBYTE *)"line", FALSE);
        t_tab(t);
        t_num(t, turn_place(turn_line[i].name));
        t_tab(t);
        t_str(t, (const UBYTE *)turn_line[i].name, FALSE);
        t_tab(t);
        t_chr(t, turn_line[i].kind ? turn_line[i].kind : '-');
        t_tab(t);
        t_num(t, turn_line[i].prio);
        t_tab(t);
        t_num(t, (now - turn_line[i].since) / 1000);
        t_chr(t, '\n');
    }
    t_str(t, (const UBYTE *)"handsoff", FALSE);
    t_tab(t);
    t_num(t, hands_off);
    t_chr(t, '\n');
    t_str(t, (const UBYTE *)"person", FALSE);
    t_tab(t);
    t_num(t, person_ms ? (LONG)((now - person_ms) / 1000) : -1);
    t_tab(t);
    t_num(t, presence_ms / 1000);
    t_chr(t, '\n');
    t_str(t, (const UBYTE *)"handskey", FALSE);
    t_tab(t);
    t_str(t, (const UBYTE *)hands_key, FALSE);
    t_chr(t, '\n');
    Permit();
}

/* HANDS (58): arg 0 ask, 1 say who this connection is, 2 take a turn (y priority,
 * w seconds, h flags), 3 give it back, 4 leave the line, 5 and 6 hands off and
 * on again (a person only). The payload names the connection, see hands_parse;
 * it sticks to the connection. */
static void hands_do(UBYTE arg, UWORD prio, UWORD secs, UWORD flags, char *payload,
                     char *who, UBYTE *kind, struct text *t)
{
    char msg[200], *name, *why;
    UBYTE k;
    LONG status = 0;

    msg[0] = 0;
    if (payload && payload[0]) {
        hands_parse(payload, &name, &k, &why);
        if (name[0]) {
            turn_copy(who, name, TURN_NAME);
            *kind = k;
        }
    } else
        why = "";
    if ((arg == 2 || arg == 3 || arg == 4) && !who[0]) {
        status = TURN_REFUSED;
        strcpy(msg, "a turn needs a name: send it with HANDS");
    } else if (arg == 2) {
        Forbid();
        status = turn_take(who, *kind, (UBYTE)(prio > 255 ? 255 : prio), secs, flags, why, now_ms(),
                           msg, sizeof(msg));
        Permit();
        if (!status)
            mon_say('C', "turn for", who);
    } else if (arg == 3) {
        Forbid();
        turn_give(who, now_ms());
        Permit();
        mon_say('C', "turn given back by", who);
    } else if (arg == 4) {
        Forbid();
        turn_leave(who);
        Permit();
    } else if ((arg == 5 || arg == 6) && *kind == 'P') {  /* a person at the remote desktop */
        set_hands_off(arg == 5, "remote desktop");
    } else if (arg == 5 || arg == 6) {
        status = TURN_REFUSED;
        strcpy(msg, "only a person may switch hands off");
    } else if (arg == 0 || arg == 1) {
        Forbid();
        status = turn_check(who, *kind, now_ms(), msg, sizeof(msg));
        Permit();
    }
    turn_report(t, who, status, msg);
}

static BOOL c_hands(struct link *l, struct channel *ch, const UBYTE *c)
{
    UWORD x = c[2] << 8 | c[3], y = c[4] << 8 | c[5];
    UWORD w = c[6] << 8 | c[7], h = c[8] << 8 | c[9];
    struct text t = {0};
    BOOL alive = TRUE;
    char *payload = x ? c_name(l, x, &alive) : NULL;

    if (!alive)
        return FALSE;
    if (x && !payload)
        return c_fault(l, ERROR_NO_FREE_STORE);
    hands_do(c[1], y, w, h, payload, ch->who, &ch->kind, &t);
    FreeVec(payload);
    return c_text(l, &t);
}

/* ARexx: HANDS, TAKE [seconds] [why], GIVE, ENDTURN, HANDSOFF, HANDSON. A script
 * on the Amiga takes its turn as "Amiga (ARexx)" with priority 95. */
static LONG rexx_turns(const UBYTE *s, struct text *t)
{
    static char rexx_who[TURN_NAME + 1] = "Amiga (ARexx)";
    static UBYTE rexx_kind = 'S';
    char msg[200];
    LONG secs = 0, n;

    msg[0] = 0;
    if (is_word(s, "HANDSOFF")) {
        set_hands_off(TRUE, "ARexx");
        t_num(t, 1);
    } else if (is_word(s, "HANDSON")) {
        set_hands_off(FALSE, "ARexx");
        t_num(t, 0);
    } else if (is_word(s, "ENDTURN")) {
        BOOL had;
        Forbid();
        had = turn_end();
        Permit();
        mon_say('C', "turn ended on the Amiga", NULL);
        t_num(t, had);
    } else if (is_word(s, "GIVE")) {
        Forbid();
        turn_give(rexx_who, now_ms());
        Permit();
        t_num(t, 0);
    } else if (is_word(s, "TAKE")) {
        s += 4;
        while (*s == ' ' || *s == '\t')
            s++;
        if ((n = StrToLong((STRPTR)s, &secs)) > 0)
            s += n;
        while (*s == ' ' || *s == '\t')
            s++;
        Forbid();
        n = turn_take(rexx_who, rexx_kind, 95, secs < 0 ? 0 : secs, TURN_OVER, (const char *)s,
                      now_ms(), msg, sizeof(msg));
        Permit();
        if (n)
            return RC_WARN;
        turn_report(t, rexx_who, 0, msg);
    } else {
        Forbid();
        n = turn_check(rexx_who, rexx_kind, now_ms(), msg, sizeof(msg));
        Permit();
        turn_report(t, rexx_who, n, msg);
    }
    return 0;
}

/* Commodities: Exchange lists amigentd as "Amigent". Inactive keeps the agents'
 * hands off, Remove quits. The hotkey (HANDSKEY) switches hands off and on. */
struct Library *CxBase;
static struct MsgPort *cx_port;
static CxObj *cx_broker;
#define CX_HANDSKEY 1

static void cx_close(void)
{
    struct Message *m;

    if (cx_broker)
        DeleteCxObjAll(cx_broker);
    cx_broker = NULL;
    if (cx_port) {
        while ((m = GetMsg(cx_port)))
            ReplyMsg(m);
        DeleteMsgPort(cx_port);
        cx_port = NULL;
    }
    if (CxBase)
        CloseLibrary(CxBase);
    CxBase = NULL;
}

static void cx_wake(void)
{
    if (cx_broker)
        ActivateCxObj(cx_broker, 1);
}

static void cx_open(void)
{
    static char descr[48];
    struct NewBroker nb;
    CxObj *hot;
    LONG err = 0;

    if (!(CxBase = OpenLibrary("commodities.library", 37)) || !(cx_port = CreateMsgPort())) {
        cx_close();
        return;
    }
    memset(&nb, 0, sizeof(nb));
    nb.nb_Version = NB_VERSION;
    nb.nb_Name = (STRPTR)"Amigent";
    nb.nb_Title = (STRPTR)(version + 6);  /* "amigentd 1.8.0 (date)" */
    strcpy(descr, "Hands off for AI agents");
    if (hands_key[0]) {
        strcat(descr, ": ");
        strncat(descr, hands_key, sizeof(descr) - 26);
    }
    descr[CBD_DESCRLEN - 1] = 0;
    nb.nb_Descr = (STRPTR)descr;
    nb.nb_Unique = NBU_UNIQUE | NBU_NOTIFY;
    nb.nb_Pri = (BYTE)cx_pri;
    nb.nb_Port = cx_port;
    if (!(cx_broker = CxBroker(&nb, &err))) {  /* another amigentd (a sibling port) has it */
        cx_close();
        return;
    }
    /* amiga.lib's HotKey(), spelt out: not every build links amiga.lib. A filter for
     * the keys, a sender that tells us, a translator that swallows the keys. */
    if (hands_key[0] && (hot = CreateCxObj(CX_FILTER, (LONG)hands_key, 0))) {
        CxObj *tell = CreateCxObj(CX_SEND, (LONG)cx_port, CX_HANDSKEY);
        CxObj *eat = CreateCxObj(CX_TRANSLATE, 0, 0);

        if (tell)
            AttachCxObj(hot, tell);
        if (eat)
            AttachCxObj(hot, eat);
        if (tell && eat && !CxObjError(hot))
            AttachCxObj(cx_broker, hot);
        else {  /* half a hotkey would swallow the keys and tell nobody */
            DeleteCxObjAll(hot);  /* takes tell and eat along when they were made */
            mon_say('E', "HANDSKEY not understood:", hands_key);
            hands_key[0] = 0;
        }
    } else
        hands_key[0] = 0;
    ActivateCxObj(cx_broker, 1);
}

static ULONG cx_signal(void)
{
    return cx_port ? 1UL << cx_port->mp_SigBit : 0;
}

static void cx_messages(void)
{
    CxMsg *m;
    ULONG type, id;

    while (cx_port && (m = (CxMsg *)GetMsg(cx_port))) {
        type = CxMsgType(m);
        id = CxMsgID(m);
        ReplyMsg((struct Message *)m);
        if (type == CXM_IEVENT && id == CX_HANDSKEY)
            set_hands_off(!hands_off, "hotkey");
        else if (type == CXM_COMMAND && id == CXCMD_DISABLE) {
            ActivateCxObj(cx_broker, 0);
            set_hands_off(TRUE, "Exchange");
        } else if (type == CXM_COMMAND && id == CXCMD_ENABLE) {
            ActivateCxObj(cx_broker, 1);
            set_hands_off(FALSE, "Exchange");
        } else if (type == CXM_COMMAND && id == CXCMD_KILL)
            quit = TRUE;
    }
}

/* The person's own input: an input handler next to Intuition's. */
static void watch_start(void)
{
    watch_irq.is_Node.ln_Type = NT_INTERRUPT;
    watch_irq.is_Node.ln_Pri = 52;  /* before Commodities (51) and Intuition (50) */
    watch_irq.is_Node.ln_Name = (char *)"amigentd person watch";
    watch_irq.is_Code = (void (*)())watch_input;
    watch_irq.is_Data = NULL;
    input_io->io_Command = IND_ADDHANDLER;
    input_io->io_Data = &watch_irq;
    watching = DoIO((struct IORequest *)input_io) == 0;
}

static void watch_stop(void)
{
    if (!watching)
        return;
    input_io->io_Command = IND_REMHANDLER;
    input_io->io_Data = &watch_irq;
    DoIO((struct IORequest *)input_io);
    watching = FALSE;
}

static BOOL chan_command(struct link *l, const UBYTE *c)
{
    UWORD x = c[2] << 8 | c[3], y = c[4] << 8 | c[5];
    UWORD w = c[6] << 8 | c[7], h = c[8] << 8 | c[9];

    if (trial[0]) {
        if (c[0] == CMD_SYSINFO) {
            struct text t = {0};
            t_str(&t, (const UBYTE *)"trial=", FALSE);
            t_str(&t, (const UBYTE *)trial, FALSE);
            t_chr(&t, '\n');
            return c_text(l, &t);
        }
        if (c[0] == CMD_PING) {
            BOOL ok = c_ok(l);
            Delay(100);  /* over TLS the answer still has to pass the pump */
            Signal(server, SIGBREAKF_CTRL_C);
            return ok;
        }
        if (c[0] != CMD_COMPRESS)
            return FALSE;
    }
    switch (c[0]) {
    case CMD_PING:
    case CMD_CHANNEL:
        return c_ok(l);
    case CMD_EXEC:
        return c_exec(l, x, y, w);
    case CMD_READ_FILE:
        return c_read(l, x, c[1] & 3 ? (ULONG)w << 16 | h : 0, c[1] & 2 ? y : ~0UL);
    case CMD_WRITE_FILE:
        return c_write(l, c[1] & 1, (c[1] & 2) != 0, x, (ULONG)w << 16 | h);
    case CMD_DIR:
    case CMD_STAT:
        return c_dir(l, x, c[0] == CMD_STAT);
    case CMD_DELETE:
    case CMD_MAKEDIR:
    case CMD_CHECKSUM:
        return c_path_cmd(l, c[0], x);
    case CMD_APPEND_AT:
        return c_append_at(l, x, (ULONG)w << 16 | h, y, (c[1] & 2) != 0);
    case CMD_PUBLISH:
        return c_publish(l, x, y);
    case CMD_RENAME:
        return c_rename(l, x, y);
    case CMD_SYSINFO:
        mon_say('C', "sysinfo", NULL);
        return c_sysinfo(l);
    case CMD_PAUSE:
        mon_say('C', x ? "pause screen" : "resume screen", NULL);
        set_pause(x);
        return c_ok(l);
    case CMD_VOLUMES:
        mon_say('C', "volumes", NULL);
        return c_volumes(l);
    case CMD_TEXT:
        mon_say('V', "read screen text", NULL);
        return c_screen_text(l);
    case CMD_NOTE: {  /* no answer: the client doesn't wait for the monitor */
        BOOL alive;
        char *text = c_name(l, x, &alive);

        if (text)
            mon_say('A', text, NULL);
        FreeVec(text);
        return alive;
    }
    case CMD_NOTICE: {  /* a line for the notice window; the PC sends it only when asked to */
        BOOL alive;
        char *text = c_name(l, x, &alive);

        if (!alive)
            return FALSE;
        if (!text)
            return c_fault(l, ERROR_NO_FREE_STORE);
        notice_push(text, x);
        FreeVec(text);
        return c_ok(l);
    }
    case CMD_WAIT:
        return c_wait(l, c[1], x, y, w);
    case CMD_COMPRESS:
        return c_compress(l, c[1]);
    case CMD_TREE:
        return c_tree(l, c[1] & 1, x, w);
    case CMD_DEBUGLOG:
        mon_say('C', "debug log", NULL);
        return c_debuglog(l, (ULONG)w << 16 | h);
    case CMD_LOADED:
        mon_say('C', "loaded libraries and programs", NULL);
        return c_loaded(l);
    case CMD_TASKS:
        mon_say('C', "tasks", NULL);
        return c_tasks(l);
    case CMD_TASKCTL:
        mon_say('C', c[1] == 1 ? "task priority" : "signal a task", NULL);
        return c_taskctl(l, c[1], x, y);
    case CMD_POKE:  /* address as hex in the name, then w:h bytes */
        return c_poke(l, x, (ULONG)w << 16 | h);
    case CMD_TRACE:
        return c_trace(l, c[1], x);
    case CMD_LOCKS:  /* a screen handle as hex in the name, none for the front one */
        mon_say('C', "who holds the layer locks", NULL);
        return c_locks(l, x);
    case CMD_CPU:  /* y seconds, every w ms */
        return c_cpu(l, y, w);
    case CMD_DRAG:  /* window as hex in the name; arg pattern, y steps, w pixels */
        return c_drag(l, c[1], x, y, w);
    case CMD_EMU68:  /* c[1]: 0 info, 2 counters, 1 set (reg, value, mask longs in x bytes) */
        return c_emu68(l, c[1], x);
    case CMD_QUIET:  /* the monitor draws nothing for y seconds; 0 ends it */
        quiet_monitor(y);
        return c_ok(l);
    case CMD_FLIGHT:  /* w/h: only snapshots after that number */
        return c_flight(l, (ULONG)w << 16 | h);
    case CMD_STUCK:
        return c_stuck(l);
    case CMD_PEEK:  /* address as hex in the name, length in w:h */
        mon_say('C', "read memory", NULL);
        return c_peek(l, x, (ULONG)w << 16 | h);
    case CMD_DEVICES:  /* c[1] bit 0: try units 0-7 too */
        return c_devices(l, c[1]);
    case CMD_RAWREAD:  /* "offset length device" in the name, y unit */
        return c_rawread(l, x, y);
    case CMD_BLOCKSUM:  /* as RAWREAD, w:h the group size */
        return c_blocksum(l, x, y, (ULONG)w << 16 | h);
#ifdef AMIGENT_APOLLO
    case CMD_AUDIO:
        if (c[1] & 1)
            return c_audio_stream(l);
        if (c[1] & 2)
            return c_ok(l); /* stop arrived with no stream on this channel */
        return c_audio(l, y);
#endif
    case CMD_PUT:  /* these carry data; take it so the next request lines up */
        if (!l_skip(l, (ULONG)w << 16 | h, IO_SECONDS))
            return FALSE;
        /* fall through */
    case CMD_RUN:
    case CMD_AUTH:
        if (!l_skip(l, x, IO_SECONDS))
            return FALSE;
    }
    return c_fail(l, 1, "not on a command channel");
}

/* The commands the spare slot takes: they only look (or break a task), so the
 * way in stays free for finding out what hangs. */
static BOOL looks_only(const UBYTE *c)
{
    switch (c[0]) {
    case CMD_PING: case CMD_CHANNEL: case CMD_SYSINFO: case CMD_TEXT: case CMD_COMPRESS:
    case CMD_NOTE: case CMD_DEBUGLOG: case CMD_LOADED: case CMD_PEEK: case CMD_TASKS:
    case CMD_TASKCTL: case CMD_LOCKS: case CMD_CPU: case CMD_QUIET: case CMD_FLIGHT:
    case CMD_STUCK: case CMD_PAUSE: case CMD_HANDS:
        return TRUE;
    case CMD_EXEC:  /* with a time limit, so it can't hold the slot */
        return (c[6] << 8 | c[7]) != 0;
    case CMD_EMU68:
        return c[1] != 1;
    }
    return FALSE;
}

static BOOL reserve_refuse(struct link *l, const UBYTE *c)
{
    return skip_payload(l, c) &&
           c_fail(l, 1, "all four command channels are busy; this spare one only takes "
                        "commands that look (STUCK, FLIGHT, TASKS, SYSINFO...)");
}

static void AMIGENT_SAVEDS channel_main(void)
{
    struct channel *c;
    struct link l;
    UBYTE cmd[10];
    char why[200];
    BOOL ok;

    Wait(SIGBREAKF_CTRL_F);
    c = FindTask(NULL)->tc_UserData;
    if ((l.base = OpenLibrary("bsdsocket.library", 4))) {
        struct Library *SocketBase = l.base;
        LONG one = 1, buffer = 32768;

        l.zp = NULL;
        l.fd = ObtainSocket(c->id, AF_INET, SOCK_STREAM, 0);
        if (l.fd < 0)
            l.fd = ObtainSocket(c->id, AF_INET, SOCK_STREAM, IPPROTO_TCP);
        if (l.fd >= 0) {
            IoctlSocket(l.fd, FIONBIO, (char *)&one);
            setsockopt(l.fd, SOL_SOCKET, SO_SNDBUF, &buffer, sizeof(buffer));
            ok = c_ok(&l);
            while (ok && l_recv(&l, cmd, sizeof(cmd), 0)) {
                c->cmd = cmd[0];
                c->started = now_ms();
                c->hung = FALSE;
                c->busy = TRUE;
                if (c->reserve && !looks_only(cmd))
                    ok = reserve_refuse(&l, cmd);
                else if (cmd[0] == CMD_HANDS)
                    ok = c_hands(&l, c, cmd);
                else if (acts(cmd) && turn_gate(c->who, c->kind, why, sizeof(why)))
                    ok = skip_payload(&l, cmd) && c_fail(&l, TURN_REFUSED, why);
                else
                    ok = chan_command(&l, cmd);
                d_end(c, FALSE);
                c->last = now_ms();
                c->busy = FALSE;
            }
            CloseSocket(l.fd);
        }
        z_free(l.zp);
        CloseLibrary(l.base);
    }
    d_end(c, TRUE);
    Forbid();
    c->proc = NULL;
    children--;
    Signal(server, 1UL << chan_gone);
}

/* A free slot, or the one idle longest when all are taken; when all four are
 * busy, the spare one, which only takes commands that look. */
static struct channel *free_channel(void)
{
    struct channel *c, *old = NULL;
    LONG k;

    for (c = chans; c < chans + CHANNELS; c++) {
        if (!c->proc) {
            c->reserve = FALSE;
            return c;
        }
        if (!c->busy && (!old || c->last < old->last))
            old = c;
    }
    if (!old) {
        c = &chans[CHANNELS];
        if (!c->proc) {
            c->reserve = TRUE;
            return c;
        }
        if (c->busy)
            return NULL;
        old = c;  /* an idle diagnosis channel makes room for the next one */
    }
    old->reserve = old == &chans[CHANNELS];
    Signal(&old->proc->pr_Task, SIGBREAKF_CTRL_C);
    for (k = 0; k < 100 && old->proc; k++)
        Delay(1);
    return old->proc ? NULL : old;
}

/* The channel process answers the CHANNEL request once it has the socket. */
static void start_channel(LONG i)
{
    struct newcomer *p = &pend[i];
    struct channel *c = free_channel();
    struct Process *proc;
    struct link l;

    if (c && (c->id = ReleaseSocket(p->fd, UNIQUE_ID)) != -1) {
        c->busy = FALSE;
        c->last = c->since = now_ms();
        c->addr = p->addr;
        c->who[0] = 0;  /* a new connection has no name until it sends HANDS */
        c->kind = 0;
        Forbid();
        children++;
        Permit();
        proc = CreateNewProcTags(NP_Entry, (ULONG)channel_main, NP_Name, (ULONG)"amigentd channel",
                                 NP_Priority, 0, NP_StackSize, 16384, NP_WindowPtr, -1, TAG_END);
        if (proc) {
            c->proc = proc;
            proc->pr_Task.tc_UserData = c;
            Signal(&proc->pr_Task, SIGBREAKF_CTRL_F);
            p->fd = -1;
            return;
        }
        Forbid();
        children--;
        Permit();
        if ((p->fd = ObtainSocket(c->id, AF_INET, SOCK_STREAM, 0)) < 0) {  /* take it back */
            p->fd = -1;
            return;
        }
    }
    l.base = SocketBase;
    l.fd = p->fd;
    l_send(&l, "\1", 1, HELLO_SECONDS);
    close_pending(i);
}

static BOOL is_input(UBYTE cmd)
{
    return cmd == CMD_MOVE || cmd == CMD_BUTTON || cmd == CMD_RAWKEY || cmd == CMD_CHAR ||
           cmd == CMD_MOVE_REL;
}

/* Mouse and keys: the answer code, nothing sent. */
static UBYTE do_input(const UBYTE *c)
{
    UWORD x = c[2] << 8 | c[3], y = c[4] << 8 | c[5];

    static WORD mon_x, mon_y;
    static UBYTE mon_b;
    char at[24], ch[2], why[200];

    /* A person at the remote desktop marks its input with h = 1 (INPUT_PERSON),
     * as the viewer may share one connection with an agent. Letting go of
     * buttons and keys is always allowed, so nothing stays pressed: a BUTTON
     * that presses nothing new (3 to 1 lets go of the right one) passes. */
    BOOL person = scr_kind == 'P' || (c[8] << 8 | c[9]) == INPUT_PERSON;

    if (!person && !(c[0] == CMD_BUTTON && !((c[1] & 7) & ~mon_b)) && !(c[0] == CMD_RAWKEY && !(c[1] & 1)) &&
        turn_gate(scr_who, scr_kind, why, sizeof(why)))
        return TURN_REFUSED;
    input_ms = now_ms();
    if ((c[0] != CMD_MOVE && c[0] != CMD_MOVE_REL) || buttons)
        acted_ms = input_ms;
    if (person)
        person_ms = input_ms;  /* a person at the remote desktop holds the agents back too */
    switch (c[0]) {
    case CMD_MOVE:
        move_to(x, y);
        mon_x = x;
        mon_y = y;
        break;
    case CMD_BUTTON:
        if ((c[1] & 7) & ~mon_b) {  /* only presses */
            mon_xy(at, mon_x, mon_y);
            mon_say('I', c[1] & 2 ? "mouse right at" : c[1] & 4 ? "mouse middle at" : "click at", at);
        }
        mon_b = c[1] & 7;
        if (c[1] & 8)
            hw_buttons(c[1] & 3);  /* through the port's pins, see hw_buttons */
        else
            set_buttons(c[1] & 7);
        break;
    case CMD_RAWKEY:
        if (c[1] & 1) {
            static const char hex[] = "0123456789ABCDEF";
            at[0] = '$';
            at[1] = hex[x >> 4 & 7];
            at[2] = hex[x & 15];
            at[3] = 0;
            mon_say('I', "key", at);
        }
        key(x & 0x7F, c[1] & 1, y);
        break;
    case CMD_CHAR:
        ch[0] = x < 256 ? (char)x : '?';
        ch[1] = 0;
        mon_say('T', ch, NULL);
        return type_char(x, y) ? 0 : 1;
    case CMD_MOVE_REL:
        if (c[1] & 8)
            hw_move_by((WORD)x, (WORD)y);  /* through the port's counters, see hw_move_by */
        else
            move_by((WORD)x, (WORD)y);
        break;
    }
    return 0;
}

/* Bytes from the screen client while a reply is going out. A whole input
 * command is done right away; anything else waits in in_cmd for its turn. */
static BOOL sneak_input(void)
{
    while (in_have < (LONG)sizeof(in_cmd) && nacks < (LONG)sizeof(acks)) {
        LONG n = recv(client, in_cmd + in_have, sizeof(in_cmd) - in_have, 0);

        if (n < 0 && Errno() == EWOULDBLOCK)
            return TRUE;
        if (n <= 0)
            return FALSE;
        in_have += n;
        net_in += n;
        if (in_have == sizeof(in_cmd) && authed && is_input(in_cmd[0])) {
            acks[nacks++] = do_input(in_cmd);
            in_have = 0;
        }
    }
    return TRUE;
}

/* The answers of input done while the last reply was on its way. */
static BOOL send_acks(void)
{
    LONG n = nacks;

    nacks = 0;
    return !n || (put(acks, n) && flush());
}

static BOOL command(const UBYTE *c)
{
    UWORD x = c[2] << 8 | c[3], y = c[4] << 8 | c[5];
    UWORD w = c[6] << 8 | c[7], h = c[8] << 8 | c[9];

    if (c[0] == CMD_AUTH)
        return auth(x);
    if (!authed)
        return refuse();
    if (is_input(c[0]))
        return reply(do_input(c));
    if ((c[0] == CMD_FRAME || c[0] == CMD_FRAME_RGB) && pause_left()) {
        x = y = 0x7FFF;  /* paused: off screen, so the answer is empty and nothing is read */
        w = h = 1;
    }
    switch (c[0]) {
    case CMD_INFO:
        return info();
    case CMD_PAUSE:
        mon_say('C', x ? "pause screen" : "resume screen", NULL);
        set_pause(x);
        return reply(0);
    case CMD_FRAME:
    case CMD_FRAME_RGB:
        mon_say('V', "screen picture", NULL);  /* the monitor counts these on one line */
        break;
    case CMD_UITREE:
        mon_say('C', "window tree", NULL);
        break;
    case CMD_MENUS:
        mon_say('C', "menus", NULL);
        break;
    case CMD_SCREENS:
        mon_say('C', "screens", NULL);
        break;
    }
    switch (c[0]) {
    case CMD_FRAME:
        frame_light = (c[1] & 24) == 24;
        frame_level = frame_light ? 0 : c[1] & 16 ? 2 : c[1] & 8 ? 1 : 0;
        /* full colour (32) replaces format 2, so it needs bits 2 and 4 */
        pix_want = (c[1] & (2 | 4 | 32)) == (2 | 4 | 32) ? 3 : 1;
        lossy_ok = pix_want == 3 && (c[1] & 64);
        if ((c[1] & (FRAME_WAIT | 2 | 1)) == (FRAME_WAIT | 2) && !pause_left())
            return frame_waited((c[1] & 4) != 0, x, y, w, h);
        if (c[1] & 2)
            return frame_asked(c[1] & 1, (c[1] & 4) != 0, x, y, w, h);
        return frame(c[1] & 1, x, y, w, h);
    case CMD_PING:
        return reply(0);
    case CMD_PUT:
    case CMD_RUN: {  /* they write and run as a channel's WRITE and EXEC do: same turns */
        char why[200];
        if (scr_kind != 'P' && turn_gate(scr_who, scr_kind, why, sizeof(why)))
            return skip(x) && (c[0] != CMD_PUT || skip((ULONG)w << 16 | h)) && reply(TURN_REFUSED);
        return c[0] == CMD_PUT ? put_file(x, (ULONG)w << 16 | h) : run_command(x);
    }
    case CMD_SETUP_END:
        setup_mode = FALSE;
        return reply(0);
    case CMD_SCREENS:
        return screens(c[1] & 1);
    case CMD_SCREEN_FRONT:
        if (c[1] & 1) {  /* from 1.5.0 (0x8000 in SCREENS): aim FRAME_RGB, move nothing */
            aim = (ULONG)x << 16 | y;
            if (aim && !open_screen(aim)) {
                aim = 0;
                return reply(1);
            }
            return reply(0);
        }
        {
            char why[200];
            if (scr_kind != 'P' && h != INPUT_PERSON && turn_gate(scr_who, scr_kind, why, sizeof(why)))
                return reply(TURN_REFUSED);
        }
        return screen_front((ULONG)x << 16 | y);
    case CMD_FRAME_RGB:
        return frame_rgb(c[1] & 1, x, y, w, h);
    case CMD_UITREE:
        return ui_tree((ULONG)x << 16 | y, (c[1] & 1) != 0, (c[1] & 2) != 0, (c[1] & 6) == 6);
    case CMD_MENUS:
        return menus();
    case CMD_WINDOW_BOX: {  /* x, y: the window's address; w, h: by how much, signed (arg 1: size) */
        char why[200];
        if (scr_kind != 'P' && !(c[1] & 2) && turn_gate(scr_who, scr_kind, why, sizeof(why)))
            return reply(TURN_REFUSED);
        mon_say('I', c[1] & 1 ? "size a window" : "move a window", NULL);
        return window_box((ULONG)x << 16 | y, c[1] & 1, (WORD)w, (WORD)h);
    }
    case CMD_CLIENT:
        client_id = (ULONG)x << 16 | y;
        return reply(client_id && owner == client_id ? 0 : 1);
    case CMD_HANDS: {  /* as on a channel; the answer is text */
        struct text t = {0};
        char *payload = x ? AllocVec(x + 1, MEMF_ANY) : NULL;

        if (x && !payload)
            return FALSE;
        if (payload) {
            if (!receive(payload, x)) {
                FreeVec(payload);
                return FALSE;
            }
            payload[x] = 0;
        }
        hands_do(c[1], y, w, h, payload, scr_who, &scr_kind, &t);
        FreeVec(payload);
        return send_text(&t);
    }
    }
    return reply(1);
}

static void serve(void)
{
    LONG n, top, i;
    ULONG heard = 0;

    while (!quit) {
        fd_set r;
        struct timeval tv = {1, 0};
        ULONG sigs = SIGBREAKF_CTRL_C | rexx_signal() | cx_signal();

        if (trial[0]) {
            if (now_ms() - start_ms >= 90000)
                return;
        } else {
            mon_stats();
            notice_tick();
        }
        for (i = 0; i < PENDING && !(pend[i].fd >= 0 && pend[i].screen); i++)
            ;
        if (i < PENDING) {  /* the newcomer wins */
            drop_client();
            client = pend[i].fd;
            client_addr = pend[i].addr;
            client_since = now_ms();
            pend[i].fd = -1;
            authed = TRUE;
            mon_say('S', "screen link up", NULL);
            client_id = 0;
            scr_who[0] = 0;  /* unnamed until it sends HANDS */
            scr_kind = 0;
            conn_serial++;  /* a new face: pref is not its picture yet */
            heard = now_ms();
            if (!command(pend[i].cmd) || !send_acks())
                lose_client();
            continue;
        }
        if (client >= 0 && now_ms() - heard > IDLE_SECONDS * 1000)
            lose_client();  /* idle */
        if (client >= 0 && in_have == sizeof(in_cmd)) {  /* came in during the last reply */
            in_have = 0;
            if (!command(in_cmd) || !send_acks())
                lose_client();
            continue;
        }
        FD_ZERO(&r);
        top = watch(&r, client);
        if (client >= 0)
            FD_SET(client, &r);
        n = WaitSelect(top + 1, &r, NULL, NULL, &tv, &sigs);
        if (sigs & SIGBREAKF_CTRL_C)
            return;
        if (sigs & rexx_signal())
            rexx_messages();
        if (sigs & cx_signal())
            cx_messages();
        if (n <= 0)
            continue;
        newcomers(&r);
        if (client < 0 || !FD_ISSET(client, &r))
            continue;
        n = recv(client, in_cmd + in_have, sizeof(in_cmd) - in_have, 0);
        if (n < 0 && Errno() == EWOULDBLOCK)
            continue;
        if (n <= 0) {
            lose_client();
            continue;
        }
        heard = now_ms();
        in_have += n;
        if (in_have == sizeof(in_cmd)) {
            in_have = 0;
            if (!command(in_cmd) || !send_acks())
                lose_client();
        }
    }
}

/* ---- TLS --------------------------------------------------------------- */

/* With AmiSSL and a certificate in TLS_FILE, a process of its own listens on
 * PORT+1. Each TLS connection gets a pump process that talks TLS to the client
 * and plain protocol to our own port on 127.0.0.1, so key, channels and
 * takeover work exactly as without TLS. The few AmiSSL calls are declared here
 * from the AmiSSL 5.27 SDK (inline/amissl_protos.h, inline/amisslmaster_protos.h,
 * amissl/tags.h, libraries/amisslmaster.h), so building needs no SDK. */

#if defined(__amigaos4__)
/* AmigaOS 4: the AmiSSL 5 SDK's headers (Makefile.os4 puts them first). AmiSSL
 * wants the interface of the caller's bsdsocket.library and hands out its own
 * interface. */
#include <proto/amisslmaster.h>
#include <proto/amissl.h>
#include <amissl/tags.h>
#include <libraries/amisslmaster.h>
#ifdef AMISSL_V4xx
/* AmiSSL 6 (OpenSSL 4) lays IAmiSSL out differently: built against it, every
 * call into the AmiSSL 5 that AMISSL_V303 opens lands on another function. */
#error "amigentd needs the AmiSSL 5 SDK headers, see Makefile.os4"
#endif
#include <openssl/ssl.h>
struct Library *AmiSSLMasterBase, *AmiSSLBase, *AmiSSLExtBase;
struct AmiSSLIFace *IAmiSSL;
#undef IAmiSSLMaster
#define IAmiSSLMaster ((struct AmiSSLMasterIFace *)os4_iface(AmiSSLMasterBase))
#define AMIGENT_SSL_SOCKET(base) AmiSSL_ISocket, (ULONG)os4_iface(base)
#define AMIGENT_SSL_IFACE AmiSSL_GetIAmiSSL, (ULONG)&IAmiSSL,
#else
typedef struct ssl_st SSL;
typedef struct ssl_ctx_st SSL_CTX;
typedef struct ssl_method_st SSL_METHOD;

struct Library *AmiSSLMasterBase, *AmiSSLBase;
#define AMIGENT_SSL_SOCKET(base) AmiSSL_SocketBase, (ULONG)(base)
#define AMIGENT_SSL_IFACE
#endif

#if defined(__amigaos4__)
#elif defined(__VBCC__)
LONG __OpenAmiSSLTags(__reg("a6") struct Library *, __reg("d0") LONG APIVersion, Tag tag, ...) =
    "\tmove.l\ta0,-(a7)\n\tlea\t4(a7),a0\n\tjsr\t-60(a6)\n\tmovea.l\t(a7)+,a0";
#define OpenAmiSSLTags(v, ...) __OpenAmiSSLTags(AmiSSLMasterBase, (v), __VA_ARGS__)
void __CloseAmiSSL(__reg("a6") struct Library *) = "\tjsr\t-42(a6)";
#define CloseAmiSSL() __CloseAmiSSL(AmiSSLMasterBase)
long __InitAmiSSL(__reg("a6") struct Library *, Tag tag, ...) =
    "\tmove.l\ta0,-(a7)\n\tlea\t4(a7),a0\n\tjsr\t-36(a6)\n\tmovea.l\t(a7)+,a0";
#define InitAmiSSL(...) __InitAmiSSL(AmiSSLBase, __VA_ARGS__)
long __CleanupAmiSSL(__reg("a6") struct Library *, Tag tag, ...) =
    "\tmove.l\ta0,-(a7)\n\tlea\t4(a7),a0\n\tjsr\t-42(a6)\n\tmovea.l\t(a7)+,a0";
#define CleanupAmiSSL(...) __CleanupAmiSSL(AmiSSLBase, __VA_ARGS__)
const SSL_METHOD *__TLS_server_method(__reg("a6") struct Library *) = "\tjsr\t-26946(a6)";
#define TLS_server_method() __TLS_server_method(AmiSSLBase)
SSL_CTX *__SSL_CTX_new(__reg("a6") struct Library *, __reg("a0") const SSL_METHOD *meth) = "\tjsr\t-8208(a6)";
#define SSL_CTX_new(m) __SSL_CTX_new(AmiSSLBase, (m))
void __SSL_CTX_free(__reg("a6") struct Library *, __reg("a0") SSL_CTX *a) = "\tjsr\t-8214(a6)";
#define SSL_CTX_free(a) __SSL_CTX_free(AmiSSLBase, (a))
int __SSL_CTX_use_certificate_chain_file(__reg("a6") struct Library *, __reg("a0") SSL_CTX *ctx,
                                         __reg("a1") const char *file) = "\tjsr\t-8508(a6)";
#define SSL_CTX_use_certificate_chain_file(c, f) __SSL_CTX_use_certificate_chain_file(AmiSSLBase, (c), (f))
int __SSL_CTX_use_PrivateKey_file(__reg("a6") struct Library *, __reg("a0") SSL_CTX *ctx,
                                  __reg("a1") const char *file, __reg("d0") int type) = "\tjsr\t-8496(a6)";
#define SSL_CTX_use_PrivateKey_file(c, f, t) __SSL_CTX_use_PrivateKey_file(AmiSSLBase, (c), (f), (t))
int __SSL_CTX_check_private_key(__reg("a6") struct Library *, __reg("a0") const SSL_CTX *ctx) = "\tjsr\t-8766(a6)";
#define SSL_CTX_check_private_key(c) __SSL_CTX_check_private_key(AmiSSLBase, (c))
SSL *__SSL_new(__reg("a6") struct Library *, __reg("a0") SSL_CTX *ctx) = "\tjsr\t-8784(a6)";
#define SSL_new(c) __SSL_new(AmiSSLBase, (c))
void __SSL_free(__reg("a6") struct Library *, __reg("a0") SSL *ssl) = "\tjsr\t-8820(a6)";
#define SSL_free(s) __SSL_free(AmiSSLBase, (s))
int __SSL_set_fd(__reg("a6") struct Library *, __reg("a0") SSL *s, __reg("d0") int fd) = "\tjsr\t-8358(a6)";
#define SSL_set_fd(s, fd) __SSL_set_fd(AmiSSLBase, (s), (fd))
int __SSL_accept(__reg("a6") struct Library *, __reg("a0") SSL *ssl) = "\tjsr\t-8826(a6)";
#define SSL_accept(s) __SSL_accept(AmiSSLBase, (s))
int __SSL_read(__reg("a6") struct Library *, __reg("a0") SSL *ssl, __reg("a1") void *buf,
               __reg("d0") int num) = "\tjsr\t-8838(a6)";
#define SSL_read(s, b, n) __SSL_read(AmiSSLBase, (s), (b), (n))
int __SSL_write(__reg("a6") struct Library *, __reg("a0") SSL *ssl, __reg("a1") const void *buf,
                __reg("d0") int num) = "\tjsr\t-8850(a6)";
#define SSL_write(s, b, n) __SSL_write(AmiSSLBase, (s), (b), (n))
int __SSL_shutdown(__reg("a6") struct Library *, __reg("a0") SSL *s) = "\tjsr\t-8994(a6)";
#define SSL_shutdown(s) __SSL_shutdown(AmiSSLBase, (s))
int __SSL_pending(__reg("a6") struct Library *, __reg("a0") const SSL *s) = "\tjsr\t-8352(a6)";
#define SSL_pending(s) __SSL_pending(AmiSSLBase, (s))
int __SSL_get_error(__reg("a6") struct Library *, __reg("a0") const SSL *s, __reg("d0") int ret) = "\tjsr\t-8880(a6)";
#define SSL_get_error(s, ret) __SSL_get_error(AmiSSLBase, (s), (ret))
unsigned long __ERR_get_error(__reg("a6") struct Library *) = "\tjsr\t-3960(a6)";
#define ERR_get_error() __ERR_get_error(AmiSSLBase)
void __ERR_error_string_n(__reg("a6") struct Library *, __reg("d0") unsigned long e, __reg("a0") char *buf,
                          __reg("d1") ULONG len) = "\tjsr\t-4026(a6)";
#define ERR_error_string_n(e, buf, len) __ERR_error_string_n(AmiSSLBase, (e), (buf), (len))
#else
#define OpenAmiSSLTags(v, ...) ({ ULONG _t[] = {__VA_ARGS__}; \
    LP2(60, LONG, OpenAmiSSLTagList, LONG, (v), d0, struct TagItem *, (struct TagItem *)_t, a0, \
        struct Library *, AmiSSLMasterBase); })
#define CloseAmiSSL() LP0NR(42, CloseAmiSSL, struct Library *, AmiSSLMasterBase)
#define InitAmiSSL(...) ({ ULONG _t[] = {__VA_ARGS__}; \
    LP1(36, LONG, InitAmiSSLA, struct TagItem *, (struct TagItem *)_t, a0, struct Library *, AmiSSLBase); })
#define CleanupAmiSSL(...) ({ ULONG _t[] = {__VA_ARGS__}; \
    LP1(42, LONG, CleanupAmiSSLA, struct TagItem *, (struct TagItem *)_t, a0, struct Library *, AmiSSLBase); })
#define TLS_server_method() LP0(26946, const SSL_METHOD *, TLS_server_method, struct Library *, AmiSSLBase)
#define SSL_CTX_new(m) LP1(8208, SSL_CTX *, SSL_CTX_new, const SSL_METHOD *, (m), a0, struct Library *, AmiSSLBase)
#define SSL_CTX_free(a) LP1NR(8214, SSL_CTX_free, SSL_CTX *, (a), a0, struct Library *, AmiSSLBase)
#define SSL_CTX_use_certificate_chain_file(c, f) LP2(8508, int, SSL_CTX_use_certificate_chain_file, \
    SSL_CTX *, (c), a0, const char *, (f), a1, struct Library *, AmiSSLBase)
#define SSL_CTX_use_PrivateKey_file(c, f, t) LP3(8496, int, SSL_CTX_use_PrivateKey_file, \
    SSL_CTX *, (c), a0, const char *, (f), a1, int, (t), d0, struct Library *, AmiSSLBase)
#define SSL_CTX_check_private_key(c) LP1(8766, int, SSL_CTX_check_private_key, \
    const SSL_CTX *, (c), a0, struct Library *, AmiSSLBase)
#define SSL_new(c) LP1(8784, SSL *, SSL_new, SSL_CTX *, (c), a0, struct Library *, AmiSSLBase)
#define SSL_free(s) LP1NR(8820, SSL_free, SSL *, (s), a0, struct Library *, AmiSSLBase)
#define SSL_set_fd(s, fd) LP2(8358, int, SSL_set_fd, SSL *, (s), a0, int, (fd), d0, struct Library *, AmiSSLBase)
#define SSL_accept(s) LP1(8826, int, SSL_accept, SSL *, (s), a0, struct Library *, AmiSSLBase)
#define SSL_read(s, b, n) LP3(8838, int, SSL_read, SSL *, (s), a0, void *, (b), a1, int, (n), d0, \
    struct Library *, AmiSSLBase)
#define SSL_write(s, b, n) LP3(8850, int, SSL_write, SSL *, (s), a0, const void *, (b), a1, int, (n), d0, \
    struct Library *, AmiSSLBase)
#define SSL_shutdown(s) LP1(8994, int, SSL_shutdown, SSL *, (s), a0, struct Library *, AmiSSLBase)
#define SSL_pending(s) LP1(8352, int, SSL_pending, const SSL *, (s), a0, struct Library *, AmiSSLBase)
/* AmiSSL 5.27 inline/amissl_protos.h: same offsets as SSL_accept above. */
#define SSL_get_error(s, ret) LP2(8880, int, SSL_get_error, const SSL *, (s), a0, LONG, (ret), d0, \
    struct Library *, AmiSSLBase)
#define ERR_get_error() LP0(3960, unsigned long, ERR_get_error, struct Library *, AmiSSLBase)
#define ERR_error_string_n(e, buf, len) LP3NR(4026, ERR_error_string_n, unsigned long, (e), d0, \
    char *, (buf), a0, ULONG, (len), d1, struct Library *, AmiSSLBase)
#endif

#define AMISSLMASTER_MIN_VERSION 5
#ifndef __amigaos4__
#define AMISSL_V303 21  /* AmiSSL 5.1, the first on OpenSSL 3 */
#define AmiSSL_SocketBase (TAG_USER + 0x01)
#define AmiSSL_ErrNoPtr (TAG_USER + 0x0b)
#define AmiSSL_UsesOpenSSLStructs (TAG_USER + 0x0c)
#define AmiSSL_GetAmiSSLBase (TAG_USER + 0x0d)
#define SSL_FILETYPE_PEM 1
#endif

/* The last failed SSL_accept. The client cannot be told: its handshake is
 * already broken. The monitor gets a copy, and this file remains after the
 * process that saw the failure has gone. Nothing shared: two pumps may fail at
 * the same time. */
static void tls_keep_accept_error(const char *text)
{
    struct Process *me = (struct Process *)FindTask(NULL);
    APTR window = me->pr_WindowPtr;
    BPTR fh;

    mon_say('E', "TLS accept:", text);
    me->pr_WindowPtr = (APTR)-1;  /* no requester for a missing T: */
    if ((fh = Open("T:amigent-tls.err", MODE_NEWFILE))) {
        Write(fh, (APTR)text, strlen(text));
        Write(fh, "\n", 1);
        Close(fh);
    }
    me->pr_WindowPtr = window;
}

#define TLS_FILE "S:amigent-tls.pem"
#define TLS_CHECK_SECONDS 10
#define TLS_PUMPS 8
#define PUMP_CONNECT_TRIES 50  /* to our own port, 100 ms apart: 5 s for a busy main loop */
#define TLS_BUFFER 4096

static struct Task *volatile tls_task;
/* tls_ready, declared above: AmiSSL is open, hello flag 2 */
static LONG tls_pumps;  /* under Forbid */
/* Pumps signalled but not yet through SSL_new. The listener must not free
 * the shared SSL_CTX while this is non-zero. */
static LONG ctx_pins;  /* under Forbid */
static struct Task *pump_task[TLS_PUMPS];  /* under Forbid, for stop_tls() */
static ULONG pump_addr[TLS_PUMPS], pump_since[TLS_PUMPS];  /* for CLIENTS */
static BYTE tls_gone = -1;  /* the listener's: a pump ended */

struct pump {
    LONG id;
    SSL *ssl;
    SSL_CTX *ctx;  /* shared with the listener; SSL_new happens on this task */
    ULONG addr;
};

/* Everything in buf to the socket, blocking. */
static BOOL send_all(struct Library *SocketBase, LONG fd, const UBYTE *buf, LONG n)
{
    LONG k;

    while (n > 0) {
        if ((k = send(fd, (UBYTE *)buf, n, 0)) <= 0)
            return FALSE;
        buf += k;
        n -= k;
    }
    return TRUE;
}

static BOOL ssl_write_all(SSL *ssl, const UBYTE *buf, LONG n)
{
    LONG k;

    while (n > 0) {
        if ((k = SSL_write(ssl, buf, n)) <= 0)
            return FALSE;
        buf += k;
        n -= k;
    }
#ifdef AMIGENT_APOLLO
    /* The music task waits on this signal between halves instead of spinning. */
    if (audio_wait && audio_task)
        Signal(audio_task, SIGBREAKF_CTRL_D);
#endif
    return TRUE;
}

/* SSL_get_error first, on this task, then the queue it inspected. */
static void note_accept_failure(SSL *ssl, int ret)
{
    char text[240], reason[80];
    char *p = text, *end = text + sizeof(text) - 1;
    unsigned long code;
    unsigned kind, scale, n = 0;

    kind = (unsigned)SSL_get_error(ssl, ret);
    if (p + 4 < end) {
        *p++ = 's';
        *p++ = 's';
        *p++ = 'l';
        *p++ = '=';
    }
    scale = 1;
    while (kind / scale >= 10)
        scale *= 10;
    while (scale && p < end) {
        *p++ = '0' + kind / scale % 10;
        scale /= 10;
    }
    while (n < 4 && (code = ERR_get_error()) != 0) {
        char *s = reason;

        reason[0] = 0;
        ERR_error_string_n(code, reason, sizeof(reason));
        if (reason[0] && p < end)
            *p++ = ' ';
        while (*s && p < end)
            *p++ = *s++;
        n++;
    }
    if (!n) {
        static const char empty[] = " queue=empty";
        const char *s = empty;

        while (*s && p < end)
            *p++ = *s++;
    }
    *p = 0;
    tls_keep_accept_error(text);
}

/* Client <-TLS-> pump <-plain-> our own port. Ends when either side does. */
static void pump(struct Library *SocketBase, LONG fd, SSL *ssl, UBYTE *buf)
{
    struct sockaddr_in addr;
    LONG inner, n, one = 1, tries;
    int accepted;

    if ((accepted = SSL_accept(ssl)) != 1) {
        note_accept_failure(ssl, accepted);
        return;
    }
    memset(&addr, 0, sizeof(addr));
    addr.sin_len = sizeof(addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons(plain_port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    /* The main process takes new connections between other work. When several
     * encrypted ones arrive at once on a slow machine, its queue can be full for
     * a moment and the connect is refused: try again for up to PUMP_CONNECT_TRIES
     * times 100 ms. */
    for (tries = 0;; tries++) {
        if ((inner = socket(AF_INET, SOCK_STREAM, 0)) < 0)
            return;
        if (connect(inner, (struct sockaddr *)&addr, sizeof(addr)) == 0)
            break;
        CloseSocket(inner);
        if (tries + 1 >= PUMP_CONNECT_TRIES || (SetSignal(0, 0) & SIGBREAKF_CTRL_C))
            return;
        Delay(5);
    }
    {
        setsockopt(inner, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
        for (;;) {
            fd_set r;
            ULONG sigs = SIGBREAKF_CTRL_C;

            FD_ZERO(&r);
            if (SSL_pending(ssl) <= 0) {  /* else data waits inside AmiSSL */
                FD_SET(fd, &r);
                FD_SET(inner, &r);
                if (WaitSelect((fd > inner ? fd : inner) + 1, &r, NULL, NULL, NULL, &sigs) < 0 ||
                    (sigs & SIGBREAKF_CTRL_C))
                    break;
            } else
                FD_SET(fd, &r);
            if (FD_ISSET(fd, &r)) {
                if ((n = SSL_read(ssl, buf, TLS_BUFFER)) <= 0 || !send_all(SocketBase, inner, buf, n))
                    break;
            }
            if (FD_ISSET(inner, &r)) {
                if ((n = recv(inner, buf, TLS_BUFFER, 0)) <= 0 || !ssl_write_all(ssl, buf, n))
                    break;
            }
        }
    }
    CloseSocket(inner);
    SSL_shutdown(ssl);
}

static void AMIGENT_SAVEDS pump_main(void)
{
    struct pump *p;
    struct Library *SocketBase;
    LONG fd, err = 0, zero = 0, n;
    struct timeval limit = {IO_SECONDS, 0};
    UBYTE *buf = AllocVec(TLS_BUFFER, MEMF_ANY);

    Wait(SIGBREAKF_CTRL_F);
    p = FindTask(NULL)->tc_UserData;
    Forbid();
    for (n = 0; n < TLS_PUMPS && pump_task[n]; n++)
        ;
    if (n < TLS_PUMPS) {
        pump_task[n] = FindTask(NULL);
        pump_addr[n] = p->addr;
        pump_since[n] = now_ms();
    }
    Permit();
    fd = -1;
    if ((SocketBase = OpenLibrary("bsdsocket.library", 4))) {
        if (buf && InitAmiSSL(AMIGENT_SSL_SOCKET(SocketBase), AmiSSL_ErrNoPtr,
                              (ULONG)&err, TAG_DONE) == 0) {
            if ((fd = ObtainSocket(p->id, AF_INET, SOCK_STREAM, 0)) < 0)
                fd = ObtainSocket(p->id, AF_INET, SOCK_STREAM, IPPROTO_TCP);
            /* SSL_new belongs to this task, after InitAmiSSL. The listener
             * used to create the SSL object and hand it over. AmiSSL keeps
             * task-local state, and a second pump using that object sent
             * records the client could not verify. */
            p->ssl = SSL_new(p->ctx);
            Forbid();
            ctx_pins--;
            Permit();
            if (fd >= 0 && p->ssl) {
                /* Blocking, but a record that stops halfway ends the link. */
                IoctlSocket(fd, FIONBIO, (char *)&zero);
                setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof(limit));
                setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &limit, sizeof(limit));
                SSL_set_fd(p->ssl, fd);
                pump(SocketBase, fd, p->ssl, buf);
                CloseSocket(fd);
            } else if (fd >= 0)
                CloseSocket(fd);
            if (p->ssl)
                SSL_free(p->ssl);
            CleanupAmiSSL(TAG_DONE);
        } else {
            Forbid();
            ctx_pins--;
            Permit();
        }
        CloseLibrary(SocketBase);
    } else {
        Forbid();
        ctx_pins--;
        Permit();
    }
    FreeVec(buf);
    FreeVec(p);
    Forbid();
    for (n = 0; n < TLS_PUMPS; n++)
        if (pump_task[n] == FindTask(NULL))
            pump_task[n] = NULL;
    tls_pumps--;
    if (tls_task)
        Signal(tls_task, 1UL << tls_gone);
    children--;
    Signal(server, 1UL << chan_gone);
}

/* Certificate and key from TLS_FILE, or NULL. */
static SSL_CTX *load_tls(void)
{
    SSL_CTX *ctx = SSL_CTX_new(TLS_server_method());

    if (ctx && SSL_CTX_use_certificate_chain_file(ctx, TLS_FILE) == 1 &&
        SSL_CTX_use_PrivateKey_file(ctx, TLS_FILE, SSL_FILETYPE_PEM) == 1 &&
        SSL_CTX_check_private_key(ctx) == 1)
        return ctx;
    if (ctx)
        SSL_CTX_free(ctx);
    return NULL;
}

/* Size and date of TLS_FILE, all 0 when it isn't there. */
static void tls_stamp(LONG *stamp)
{
    struct FileInfoBlock *fib = AllocDosObject(DOS_FIB, NULL);
    BPTR lock = Lock(TLS_FILE, SHARED_LOCK);

    stamp[0] = stamp[1] = stamp[2] = stamp[3] = 0;
    if (lock && fib && Examine(lock, fib)) {
        stamp[0] = fib->fib_Size + 1;
        stamp[1] = fib->fib_Date.ds_Days;
        stamp[2] = fib->fib_Date.ds_Minute;
        stamp[3] = fib->fib_Date.ds_Tick;
    }
    if (lock)
        UnLock(lock);
    FreeDosObject(DOS_FIB, fib);
}

static LONG tls_listen(struct Library *SocketBase)
{
    struct sockaddr_in addr;
    LONG fd = socket(AF_INET, SOCK_STREAM, 0), one = 1;

    if (fd < 0)
        return -1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    memset(&addr, 0, sizeof(addr));
    addr.sin_len = sizeof(addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons(plain_port + 1);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0 && listen(fd, TLS_PUMPS) == 0)
        return fd;
    CloseSocket(fd);
    return -1;
}

static void tls_accept(struct Library *SocketBase, LONG listen_fd, SSL_CTX *ctx)
{
    struct sockaddr_in addr;
    LONG len = sizeof(addr), fd, one = 1, full;
    struct pump *p = NULL;
    struct Process *proc;

    if ((fd = accept(listen_fd, (struct sockaddr *)&addr, AMIGENT_SOCKLEN(&len))) < 0)
        return;
    Forbid();
    full = tls_pumps >= TLS_PUMPS;
    Permit();
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    /* The pump calls SSL_new after its own InitAmiSSL. Creating it here
     * would bind the object to the listener's task state. */
    if (!full && (p = AllocVec(sizeof(*p), MEMF_CLEAR)) &&
        (p->id = ReleaseSocket(fd, UNIQUE_ID)) != -1) {
        p->ctx = ctx;
        p->addr = addr.sin_addr.s_addr;
        Forbid();
        tls_pumps++;
        ctx_pins++;
        children++;
        Permit();
        proc = CreateNewProcTags(NP_Entry, (ULONG)pump_main, NP_Name, (ULONG)"amigentd tls",
                                 NP_Priority, 0, NP_StackSize, 65536, TAG_END);
        if (proc) {
            proc->pr_Task.tc_UserData = p;
            Signal(&proc->pr_Task, SIGBREAKF_CTRL_F);
            return;
        }
        Forbid();
        tls_pumps--;
        ctx_pins--;
        children--;
        Permit();
        fd = ObtainSocket(p->id, AF_INET, SOCK_STREAM, 0);
    }
    FreeVec(p);
    if (fd >= 0)
        CloseSocket(fd);
}

/* Opens AmiSSL; listens while TLS_FILE is there, and reloads it when it changes. */
static void AMIGENT_SAVEDS tls_main(void)
{
    struct Library *SocketBase;
    SSL_CTX *ctx = NULL;
    LONG listen_fd = -1, err = 0, seen[4] = {0, 0, 0, 0}, now[4], n;
    ULONG sigs;

    Wait(SIGBREAKF_CTRL_F);
    if ((tls_gone = AllocSignal(-1)) >= 0 && (SocketBase = OpenLibrary("bsdsocket.library", 4))) {
        if ((AmiSSLMasterBase = OpenLibrary("amisslmaster.library", AMISSLMASTER_MIN_VERSION))) {
            if (OpenAmiSSLTags(AMISSL_V303, AmiSSL_UsesOpenSSLStructs, FALSE,
                               AmiSSL_GetAmiSSLBase, (ULONG)&AmiSSLBase, AMIGENT_SSL_IFACE
                               AMIGENT_SSL_SOCKET(SocketBase),
                               AmiSSL_ErrNoPtr, (ULONG)&err, TAG_DONE) == 0) {
                tls_ready = TRUE;
                for (;;) {
                    struct timeval tv = {TLS_CHECK_SECONDS, 0};
                    fd_set r;

                    tls_stamp(now);
                    /* A file that failed to load is tried again: it may have been
                     * caught half written, with the stamp it ends up with.
                     * A pump may still be between its signal and SSL_new.
                     * Freeing the context in that window would leave SSL_new
                     * with a freed SSL_CTX. The next pass retries. */
                    Forbid();
                    n = ctx_pins;
                    Permit();
                    if (!n && (memcmp(now, seen, sizeof(now)) || (now[0] && !ctx))) {
                        memcpy(seen, now, sizeof(now));
                        if (ctx)
                            SSL_CTX_free(ctx);  /* an open pump's SSL holds the rest */
                        ctx = now[0] ? load_tls() : NULL;
                    }
                    if (ctx && listen_fd < 0)
                        listen_fd = tls_listen(SocketBase);
                    if (!ctx && listen_fd >= 0) {
                        CloseSocket(listen_fd);
                        listen_fd = -1;
                    }
                    tls_open = listen_fd >= 0;
                    sigs = SIGBREAKF_CTRL_C;
                    if (listen_fd >= 0) {
                        FD_ZERO(&r);
                        FD_SET(listen_fd, &r);
                        n = WaitSelect(listen_fd + 1, &r, NULL, NULL, &tv, &sigs);
                    } else {
                        sigs = wait_ms(TLS_CHECK_SECONDS * 1000L, sigs);
                        n = 0;
                    }
                    if (sigs & SIGBREAKF_CTRL_C)
                        break;
                    if (n > 0 && listen_fd >= 0 && FD_ISSET(listen_fd, &r))
                        tls_accept(SocketBase, listen_fd, ctx);
                }
                tls_open = FALSE;
                if (listen_fd >= 0)
                    CloseSocket(listen_fd);
                for (;;) {  /* the pumps run in AmiSSL: it stays open until they end */
                    Forbid();
                    n = tls_pumps;
                    Permit();
                    if (!n)
                        break;
                    Wait(1UL << tls_gone);
                }
                if (ctx)
                    SSL_CTX_free(ctx);
                tls_ready = FALSE;
                CloseAmiSSL();
            }
            CloseLibrary(AmiSSLMasterBase);
        }
        CloseLibrary(SocketBase);
    }
    Forbid();
    tls_task = NULL;
    children--;
    Signal(server, 1UL << chan_gone);
}

/* Ctrl-C to the listener and every pump. */
static void stop_tls(void)
{
    LONG i;

    Forbid();
    if (tls_task)
        Signal(tls_task, SIGBREAKF_CTRL_C);
    for (i = 0; i < TLS_PUMPS; i++)
        if (pump_task[i])
            Signal(pump_task[i], SIGBREAKF_CTRL_C);
    Permit();
}

/* ---- start ------------------------------------------------------------ */

/* ---- ARexx --------------------------------------------------------------- */

/* Port AMIGENT, or AMIGENT.<port> when a first copy has it. The main process
 * answers between two looks at the network, so a reply takes a few ms; while a
 * frame goes out, between two tiles. See "arexx" in docs/PROTOCOL.md. */
#ifdef __amigaos4__
struct Library *RexxSysBase;  /* the OS4 SDK declares it so */
#define RxsLib Library
#else
struct RxsLib *RexxSysBase;
#endif
static struct MsgPort *rexx_port;
static char rexx_name[20];

static void rexx_open(UWORD port)
{
    if (!(RexxSysBase = (struct RxsLib *)OpenLibrary("rexxsyslib.library", 36)) ||
        !(rexx_port = CreateMsgPort()))
        return;  /* no ARexx, no port: the rest runs regardless */
    strcpy(rexx_name, "AMIGENT");
    Forbid();
    if (FindPort(rexx_name)) {  /* a sibling on another port got here first */
        char *d = rexx_name + 7;
        UWORD v = port, div = 10000;
        *d++ = '.';
        while (div > 1 && v / div == 0)
            div /= 10;
        for (; div; div /= 10)
            *d++ = '0' + v / div % 10;
        *d = 0;
    }
    rexx_port->mp_Node.ln_Name = rexx_name;
    rexx_port->mp_Node.ln_Pri = 0;
    AddPort(rexx_port);
    Permit();
}

static void rexx_close(void)
{
    struct RexxMsg *m;

    if (rexx_port) {
        Forbid();
        RemPort(rexx_port);
        Permit();
        while ((m = (struct RexxMsg *)GetMsg(rexx_port))) {  /* nobody waits forever */
            m->rm_Result1 = RC_FATAL;
            m->rm_Result2 = 0;
            ReplyMsg((struct Message *)m);
        }
        DeleteMsgPort(rexx_port);
        rexx_port = NULL;
    }
    if (RexxSysBase)
        CloseLibrary((struct Library *)RexxSysBase);
    RexxSysBase = NULL;
}

static ULONG rexx_signal(void)
{
    return rexx_port ? 1UL << rexx_port->mp_SigBit : 0;
}

static void t_ip(struct text *t, ULONG a)
{
    t_num(t, a >> 24 & 255), t_chr(t, '.');
    t_num(t, a >> 16 & 255), t_chr(t, '.');
    t_num(t, a >> 8 & 255), t_chr(t, '.');
    t_num(t, a & 255);
}

static void t_line(struct text *t, const char *key, LONG v)
{
    t_str(t, (const UBYTE *)key, FALSE);
    t_chr(t, '=');
    t_num(t, v);
    t_chr(t, '\n');
}

static void t_flag(struct text *t, const char *key, BOOL on)
{
    t_str(t, (const UBYTE *)key, FALSE);
    t_str(t, (const UBYTE *)(on ? "=on" : "=off"), FALSE);
    t_chr(t, '\n');
}

/* kind, address, seconds connected; a tab between, a line each. */
static void t_client(struct text *t, const char *kind, ULONG addr, ULONG since)
{
    t_str(t, (const UBYTE *)kind, FALSE);
    t_chr(t, '\t');
    t_ip(t, addr);
    t_chr(t, '\t');
    t_num(t, (now_ms() - since) / 1000);
    t_chr(t, '\n');
}

static LONG count_channels(void)
{
    LONG i, n = 0;

    for (i = 0; i < CHANNEL_SLOTS; i++)
        if (chans[i].proc)
            n++;
    return n;
}

static void rexx_status(struct text *t)
{
    const UBYTE *s;
    LONG i, n = 0;

    t_str(t, (const UBYTE *)"version=", FALSE);
    for (s = (const UBYTE *)version + 15; *s && *s != ' '; s++)  /* past "$VER: amigentd " */
        t_chr(t, *s);
    t_chr(t, '\n');
    t_line(t, "protocol", PROTOCOL_VERSION);
    t_line(t, "port", plain_port);
    t_line(t, "uptime", (now_ms() - start_ms) / 1000);
    t_flag(t, "tls", tls_open);
    t_flag(t, "tls_only", tls_only);
    t_flag(t, "setup", setup_mode);
    t_flag(t, "key", secret_len > 0);
    t_line(t, "screen", client >= 0);
    t_line(t, "channels", count_channels());
    Forbid();
    t_line(t, "tls_clients", tls_pumps);
    Permit();
    for (i = 0; i < PENDING; i++)
        if (pend[i].fd >= 0)
            n++;
    t_line(t, "pending", n);
    t_line(t, "paused", pause_left());
    Forbid();
    t_line(t, "turn", turn_held);
    t_line(t, "waiting", turn_waiting);
    Permit();
    t_flag(t, "handsoff", hands_off);
    t_flag(t, "commodity", cx_broker != NULL);
}

static void rexx_clients(struct text *t)
{
    LONG i;

    if (client >= 0)
        t_client(t, "screen", client_addr, client_since);
    for (i = 0; i < CHANNEL_SLOTS; i++)
        if (chans[i].proc)
            t_client(t, "channel", chans[i].addr, chans[i].since);
    for (i = 0; i < PENDING; i++)
        if (pend[i].fd >= 0)
            t_client(t, "pending", pend[i].addr, pend[i].since);
    Forbid();
    for (i = 0; i < TLS_PUMPS; i++)
        if (pump_task[i])
            t_client(t, "tls", pump_addr[i], pump_since[i]);
    Permit();
}

/* Same word, ignoring case; the rest of the line may only be blanks or args. */
static BOOL is_word(const UBYTE *s, const char *w)
{
    for (; *w; s++, w++)
        if ((*s & 0xDF) != *w)
            return FALSE;
    return *s == 0 || *s == ' ' || *s == '\t';
}

/* PAUSE [seconds]: without a number it tells the seconds left; the result is
 * always the seconds left afterwards. */
static LONG rexx_pause(const UBYTE *s, struct text *t)
{
    ULONG v = 0;
    BOOL digits = FALSE;

    while (*s == ' ' || *s == '\t')
        s++;
    while (*s >= '0' && *s <= '9') {
        if (v <= PAUSE_MAX)
            v = v * 10 + (*s - '0');
        digits = TRUE;
        s++;
    }
    while (*s == ' ' || *s == '\t')
        s++;
    if (*s)
        return RC_ERROR;
    if (digits)
        set_pause(v);
    t_num(t, pause_left());
    return 0;
}

/* An argument as AllocVec'd text: blanks around it and one pair of quotes off,
 * so 'TYPE "hello"' and 'TYPE hello' type the same. */
static UBYTE *rexx_arg(const UBYTE *s)
{
    LONG n;
    UBYTE *a;

    while (*s == ' ' || *s == '\t')
        s++;
    n = strlen((const char *)s);
    while (n && (s[n - 1] == ' ' || s[n - 1] == '\t'))
        n--;
    if (n >= 2 && (s[0] == '"' || s[0] == '\'') && s[n - 1] == s[0]) {
        s++;
        n -= 2;
    }
    if ((a = AllocVec(n + 1, MEMF_ANY)) != NULL) {
        memcpy(a, s, n);
        a[n] = 0;
    }
    return a;
}

static const struct { const char *name; UBYTE code; } key_names[] = {
    {"space", 0x40}, {"backspace", 0x41}, {"tab", 0x42}, {"enter", 0x43}, {"return", 0x44},
    {"esc", 0x45}, {"escape", 0x45}, {"del", 0x46}, {"delete", 0x46}, {"up", 0x4C},
    {"down", 0x4D}, {"right", 0x4E}, {"left", 0x4F}, {"help", 0x5F},
    {"f1", 0x50}, {"f2", 0x51}, {"f3", 0x52}, {"f4", 0x53}, {"f5", 0x54},
    {"f6", 0x55}, {"f7", 0x56}, {"f8", 0x57}, {"f9", 0x58}, {"f10", 0x59}
};
static const struct { const char *name; UWORD bits; } qual_names[] = {
    {"shift", IEQUALIFIER_LSHIFT}, {"ctrl", IEQUALIFIER_CONTROL}, {"alt", IEQUALIFIER_LALT},
    {"lamiga", IEQUALIFIER_LCOMMAND}, {"ramiga", IEQUALIFIER_RCOMMAND}
};
#define COUNT(a) ((LONG)(sizeof(a) / sizeof((a)[0])))

/* Does s[0..n) spell name, whatever the case? */
static BOOL same_name(const UBYTE *s, LONG n, const char *name)
{
    LONG i;

    for (i = 0; i < n; i++)
        if (!name[i] || (s[i] | 0x20) != name[i])
            return FALSE;
    return !name[n];
}

/* One key as words, "ctrl c", "lamiga+q", "shift tab", "return": qualifiers
 * first, the key last, a key name or one character. Pressed and let go. */
static BOOL press_named(const UBYTE *s, LONG len)
{
    UWORD qual = 0;
    LONG i, n;

    for (;;) {
        while (len && (*s == ' ' || *s == '\t' || *s == '+' && len > 1))
            s++, len--;
        for (n = 0; n < len && s[n] != ' ' && s[n] != '\t' && (s[n] != '+' || n == 0); n++)
            ;
        if (!n)
            return FALSE;
        if (n == len)
            break;  /* the last word is the key */
        for (i = 0; i < COUNT(qual_names) && !same_name(s, n, qual_names[i].name); i++)
            ;
        if (i == COUNT(qual_names))
            return FALSE;
        qual |= qual_names[i].bits;
        s += n;
        len -= n;
    }
    for (i = 0; i < COUNT(key_names); i++)
        if (same_name(s, n, key_names[i].name)) {
            key(key_names[i].code, TRUE, qual);
            key(key_names[i].code, FALSE, qual);
            return TRUE;
        }
    return n == 1 && type_char(*s, qual);
}

/* TYPE <text>: typed through the Amiga's own keymap, so umlauts come out
 * right. Keys go in angle brackets, "<return>", "<ctrl c>", "<lamiga q>";
 * "<<" is a "<". rc 5 at the first character or key name that is not known;
 * what came before it is typed. */
static LONG rexx_type(const UBYTE *s)
{
    UBYTE *text = rexx_arg(s), *p, *end;
    LONG rc = 0;

    if (!text)
        return RC_ERROR;
    for (p = text; *p && !rc; p++) {
        if (*p == '<' && p[1] == '<') {
            if (!type_char('<', 0))
                rc = RC_WARN;
            p++;
        } else if (*p == '<' && (end = (UBYTE *)strchr((char *)p + 1, '>')) != NULL) {
            if (!press_named(p + 1, end - p - 1))
                rc = RC_WARN;
            p = end;
        } else if (!type_char(*p, 0))
            rc = RC_WARN;
    }
    FreeVec(text);
    return rc;
}

/* KEY <name>: one key, written as inside the brackets of TYPE. */
static LONG rexx_key(const UBYTE *s)
{
    UBYTE *name = rexx_arg(s);
    LONG rc;

    if (!name)
        return RC_ERROR;
    rc = *name && press_named(name, strlen((char *)name)) ? 0 : RC_WARN;
    FreeVec(name);
    return rc;
}

/* ACTIVATEWINDOW <pattern>: the first window on any screen whose title
 * matches the AmigaDOS pattern ("*" works as "#?"); plain text matches a part
 * of the title. Its screen and the window come to the front and it gets the
 * keys. The result is the title; rc 5 when no window matched. */
static LONG rexx_activate(const UBYTE *s, struct text *t)
{
    UBYTE *arg = rexx_arg(s), *pat = NULL, *src = NULL, *q;
    const UBYTE *a;
    struct Screen *scr;
    struct Window *win, *found = NULL;
    ULONG lock;
    LONG n, rc = RC_WARN;
    BOOL wild = FALSE;

    if (!arg)
        return RC_ERROR;
    n = strlen((char *)arg);
    for (a = arg; *a; a++)
        if (strchr("#?*()|~[]%'", *a))
            wild = TRUE;
    if (n && (src = AllocVec(2 * n + 5, MEMF_ANY)) && (pat = AllocVec(4 * n + 12, MEMF_ANY))) {
        q = src;
        if (!wild)
            *q++ = '#', *q++ = '?';
        for (a = arg; *a; a++)
            if (*a == '*')
                *q++ = '#', *q++ = '?';
            else
                *q++ = *a;
        if (!wild)
            *q++ = '#', *q++ = '?';
        *q = 0;
        if (ParsePatternNoCase(src, pat, 4 * n + 12) >= 0) {
            lock = LockIBase(0);
            for (scr = IntuitionBase->FirstScreen; scr && !found; scr = scr->NextScreen)
                for (win = scr->FirstWindow; win && !found; win = win->NextWindow)
                    if (win->Title && MatchPatternNoCase(pat, win->Title)) {
                        found = win;
                        t_str(t, win->Title, FALSE);
                    }
            UnlockIBase(lock);
        } else
            rc = RC_ERROR;
    }
    if (found && held()) {  /* ScreenToFront would wait for as long as that lasts */
        found = NULL;
        t->len = 0;
    }
    if (found) {  /* Intuition must not be called under LockIBase */
        ScreenToFront(found->WScreen);
        WindowToFront(found);
        ActivateWindow(found);
        rc = 0;
    }
    FreeVec(pat);
    FreeVec(src);
    FreeVec(arg);
    return rc;
}

/* BUSY: why clicks and keys would not get through now. "menu" while a menu
 * is open, "held" while Intuition holds back new windows (a popup left open);
 * empty when neither. */
static void rexx_busy(struct text *t)
{
    char h = held();

    if (h)
        t_str(t, (const UBYTE *)(h == 'm' ? "menu" : "held"), FALSE);
}

/* All messages waiting on the port: answer each, a result string if asked. */
static void rexx_messages(void)
{
    struct RexxMsg *m;

    while (rexx_port && (m = (struct RexxMsg *)GetMsg(rexx_port))) {
        struct text t = {NULL, 0, 0, FALSE};
        const UBYTE *s = (const UBYTE *)m->rm_Args[0];
        LONG rc = 0;

        while (s && (*s == ' ' || *s == '\t'))
            s++;
        if ((m->rm_Action & RXCODEMASK) != RXCOMM || !s)
            rc = RC_ERROR;
        else if (is_word(s, "STATUS"))
            rexx_status(&t);
        else if (is_word(s, "CLIENTS"))
            rexx_clients(&t);
        else if (is_word(s, "VERSION"))
            t_str(&t, (const UBYTE *)version + 6, FALSE);  /* past "$VER: " */
        else if (is_word(s, "PAUSE"))
            rc = rexx_pause(s + 5, &t);
        else if (is_word(s, "RESUME")) {
            set_pause(0);
            t_num(&t, 0);
        } else if (is_word(s, "ACTIVATEWINDOW"))
            rc = rexx_activate(s + 14, &t);
        else if (is_word(s, "TYPE"))
            rc = rexx_type(s + 4);
        else if (is_word(s, "KEY"))
            rc = rexx_key(s + 3);
        else if (is_word(s, "BUSY"))
            rexx_busy(&t);
        else if (is_word(s, "MARK")) {  /* a line into the kprintf ring, as from kprintf */
            const UBYTE *p = s + 4;
            while (*p == ' ' || *p == '\t')
                p++;
            if (dbg_ring) {
                LONG n;  /* 256 at most: interrupts are off meanwhile */
                Disable();
                for (n = 0; *p && n < 256; p++, n++)
                    dbg_ring[dbg_total++ & (DBG_SIZE - 1)] = *p;
                dbg_ring[dbg_total++ & (DBG_SIZE - 1)] = '\n';
                Enable();
                t_num(&t, dbg_total);
            } else
                t_num(&t, 0);  /* no ring (NODEBUG, AmigaOS 4): nothing kept, count 0 */
        } else if (is_word(s, "HANDS") || is_word(s, "TAKE") || is_word(s, "GIVE") ||
                 is_word(s, "ENDTURN") || is_word(s, "HANDSOFF") || is_word(s, "HANDSON"))
            rc = rexx_turns(s, &t);
        else if (is_word(s, "HELP"))
            t_str(&t, (const UBYTE *)"STATUS CLIENTS VERSION PAUSE RESUME ACTIVATEWINDOW TYPE KEY BUSY "
                                     "HANDS TAKE GIVE ENDTURN HANDSOFF HANDSON MARK HELP QUIT", FALSE);
        else if (is_word(s, "QUIT")) {
            t_str(&t, (const UBYTE *)"bye", FALSE);
            quit = TRUE;  /* the main loop sees it on its next turn */
        } else
            rc = RC_ERROR;
        m->rm_Result1 = rc;
        m->rm_Result2 = 0;
        if (!rc && (m->rm_Action & RXFF_RESULT)) {
            if (t.broke)
                m->rm_Result1 = RC_ERROR;
            else  /* the text minus a trailing newline, as ARexx likes it */
                m->rm_Result2 = (LONG)CreateArgstring((STRPTR)(t.buf ? t.buf : (UBYTE *)""),
                                                      t.len && t.buf[t.len - 1] == '\n' ? t.len - 1 : t.len);
        }
        FreeVec(t.buf);
        ReplyMsg((struct Message *)m);
    }
}


static BOOL broken(void)
{
    return (SetSignal(0, SIGBREAKF_CTRL_C) & SIGBREAKF_CTRL_C) != 0;
}

/* ---- keep: what survives a warm restart (1.8.0) -------------------------- */

/* The flight recorder's ring and the kprintf ring live in one block that exec
 * gives back to us after a warm restart: it is on exec's KickMem list, whose
 * blocks exec allocates again before anything else at boot (as reset-proof RAM
 * disks do). A cold start or power off clears it, as it should. amigentd finds
 * the block again when it starts: the snapshots from before become the flight
 * recorder's "before" part, and the kprintf ring goes on where it stopped, with
 * a line that marks the restart. On a normal quit the block is taken off the
 * list and freed. Not in a trial or a second copy on another port. */
#define KEEP_MAGIC 0x414D4B50UL  /* "AMKP" */
#define KEEP_VERSION 1

struct keep {
    struct MemList ml;  /* one entry: this block */
    ULONG magic, version, size;
    char name[16];      /* the MemList's name, in the block: our program may be gone */
    ULONG starts;       /* how often an amigentd started with it */
    ULONG clock;        /* when the last one started, clock_now() */
    ULONG dbg_bytes;    /* the kprintf ring's count, as dbg_total */
    struct fl_ring ring;
    UBYTE dbg[DBG_SIZE];
};

static void keep_sum(void)
{
    SysBase->KickCheckSum = (APTR)SumKickData();
}

/* Did exec give the block back at boot? Memory that an expansion adds after
 * exec went through the KickMem list (or one that refused it) keeps the old
 * bytes, magic and all, while being free: then no chunk of free memory may lie
 * in it. Callers hold Forbid. */
static BOOL keep_owned(const struct keep *k, ULONG size)
{
    struct MemHeader *mh;
    struct MemChunk *mc;
    ULONG lo = (ULONG)k, hi = lo + size, n;

    for (mh = (struct MemHeader *)SysBase->MemList.lh_Head; mh->mh_Node.ln_Succ;
         mh = (struct MemHeader *)mh->mh_Node.ln_Succ) {
        if (lo < (ULONG)mh->mh_Lower || hi > (ULONG)mh->mh_Upper)
            continue;
        for (mc = mh->mh_First, n = 0; mc && n < 200000; mc = mc->mc_Next, n++)
            if ((ULONG)mc < hi && (ULONG)mc + mc->mc_Bytes > lo)
                return FALSE;
        return n < 200000;
    }
    return FALSE;
}

/* Takes the block off exec's list; frees it only when it is really ours. */
static void keep_drop(struct keep *k, BOOL owned)
{
    struct MemList **at;
    LONG i;

    Forbid();
    for (at = (struct MemList **)&SysBase->KickMemPtr, i = 0; *at && i < 64;
         at = (struct MemList **)&(*at)->ml_Node.ln_Succ, i++) {
        if (((ULONG)*at & 1) || !TypeOfMem(*at))
            break;
        if (*at == &k->ml) {
            *at = (struct MemList *)k->ml.ml_Node.ln_Succ;
            break;
        }
    }
    keep_sum();
    Permit();
    if (owned)
        FreeMem(k, k->ml.ml_ME[0].me_Length);
}

/* The flight ring from before a crash is read only when its numbers make sense. */
static BOOL keep_ring_ok(struct fl_ring *r)
{
    LONG i;

    if (r->head < 0 || r->head >= FL_RING || r->count < 0 || r->count > FL_RING)
        return FALSE;
    for (i = 0; i < FL_RING; i++) {
        struct fl_snap *s = &r->snap[i];
        LONG j;

        if (s->ntasks > FL_TASKS)
            return FALSE;
        s->front[sizeof(s->front) - 1] = s->active[sizeof(s->active) - 1] = 0;
        s->last[sizeof(s->last) - 1] = s->devices[sizeof(s->devices) - 1] = 0;
        s->stuck[sizeof(s->stuck) - 1] = 0;
        for (j = 0; j < FL_TASKS; j++)
            s->tasks[j].name[FL_NAME - 1] = 0;
    }
    return TRUE;
}

static void keep_open(void)
{
    struct MemList *ml;
    struct keep *k = NULL;
    static const char mark[] = "\n--- amigentd started again; what is above came before the restart ---\n";
    LONG i;

    /* AmigaOS 4 keeps no KickMem list across a reset. */
    if (SysBase->LibNode.lib_Version < 36 || os4_here())
        return;
    Forbid();
    /* At most 64 entries, each in real memory: a list that a crash left
     * broken must not take the Amiga with it. */
    for (ml = (struct MemList *)SysBase->KickMemPtr, i = 0; ml && i < 64;
         ml = (struct MemList *)ml->ml_Node.ln_Succ, i++) {
        if (((ULONG)ml & 1) || !TypeOfMem(ml))
            break;
        if (ml->ml_NumEntries == 1 && ml->ml_ME[0].me_Addr == (APTR)ml &&
            ml->ml_ME[0].me_Length >= sizeof(struct MemList) + 16 &&
            ((struct keep *)ml)->magic == KEEP_MAGIC) {
            k = (struct keep *)ml;
            break;
        }
    }
    if (k && !keep_owned(k, ml->ml_ME[0].me_Length)) {
        Permit();
        keep_drop(k, FALSE);  /* exec did not give it back: not ours to touch */
        k = NULL;
    } else
        Permit();
    if (k && (k->magic != KEEP_MAGIC || k->version != KEEP_VERSION || k->size != sizeof(*k))) {
        keep_drop(k, TRUE);   /* an older amigentd's: let it go, then make our own */
        k = NULL;
    }
    if (k) {
        keep = k;
        keep_reused = TRUE;
        k->starts++;
        k->dbg_bytes &= 0x7FFFFFFFUL;
        if (!keep_ring_ok(&k->ring))
            k->ring.count = 0;
        if (k->ring.count) {  /* the snapshots from before, as the file would have them */
            struct text t = {0};

            t_chr(&t, 'R');
            t_tab(&t);
            t_num(&t, fl_at(&k->ring, k->ring.count - 1)->clock);
            t_tab(&t);
            t_num(&t, 0);
            t_chr(&t, '\n');
            for (i = 0; i < k->ring.count; i++)
                fl_lines(&t, fl_at(&k->ring, i));
            if (!t.broke) {
                fl_before = (char *)t.buf;
                fl_before_len = t.len;
            } else
                FreeVec(t.buf);
        }
        memset(&k->ring, 0, sizeof(k->ring));
        for (i = 0; mark[i]; i++)
            k->dbg[k->dbg_bytes++ & (DBG_SIZE - 1)] = (UBYTE)mark[i];
    } else {
        /* Memory exec can hand out again before expansions add theirs. */
        if (!(k = AllocMem(sizeof(*k), MEMF_PUBLIC | MEMF_CLEAR |
                                       (SysBase->LibNode.lib_Version >= 39 ? MEMF_KICK : MEMF_CHIP))))
            return;
        k->ml.ml_Node.ln_Type = NT_MEMORY;
        strcpy(k->name, "amigentd keep");
        k->ml.ml_Node.ln_Name = k->name;
        k->ml.ml_NumEntries = 1;
        k->ml.ml_ME[0].me_Addr = (APTR)k;
        k->ml.ml_ME[0].me_Length = sizeof(*k);
        k->magic = KEEP_MAGIC;
        k->version = KEEP_VERSION;
        k->size = sizeof(*k);
        k->starts = 1;
        keep = k;
        Forbid();
        k->ml.ml_Node.ln_Succ = (struct Node *)SysBase->KickMemPtr;
        SysBase->KickMemPtr = (APTR)k;
        keep_sum();
        Permit();
    }
    k->clock = clock_now();  /* when this amigentd started */
    keep_dbg = k->dbg;
    dbg_count = &k->dbg_bytes;
}

/* Off exec's list, and freed: nothing of ours runs any more. */
static void keep_close(void)
{
    if (!keep)
        return;
    keep_drop(keep, TRUE);
    keep = NULL;
    keep_dbg = NULL;
    dbg_count = &dbg_own_total;
}

/* At boot the network may come up after us, so keep asking. */
static struct Library *wait_for(const char *name, ULONG version)
{
    struct Library *lib;

    while (!(lib = OpenLibrary(name, version))) {
        if (broken())
            return NULL;
        Delay(100);
    }
    return lib;
}

static BOOL listen_on(UWORD port)
{
    struct sockaddr_in addr;
    LONG one = 1, tries;
    BOOL running;

    /* After an amigentd that served many connections quits, the TCP stack can
     * keep its port taken (EADDRINUSE, SO_REUSEADDR or not) for about a minute
     * (seen with AmiNetXDuo): 90 s. */
    for (tries = 0; tries < 45 && !broken(); tries++) {
        listener = socket(AF_INET, SOCK_STREAM, 0);
        if (listener >= 0) {
            setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
            memset(&addr, 0, sizeof(addr));
            addr.sin_len = sizeof(addr);
            addr.sin_family = AF_INET;
            addr.sin_port = htons(port);
            addr.sin_addr.s_addr = htonl(INADDR_ANY);
            if (bind(listener, (struct sockaddr *)&addr, sizeof(addr)) == 0 &&
                listen(listener, LISTEN_QUEUE) == 0)
                return TRUE;
            CloseSocket(listener);
            listener = -1;
        }
        Forbid();
        running = FindPort("AMIGENT") != NULL;  /* our own port opens later */
        Permit();
        if (running)
            break;  /* another amigentd has the port: no point in waiting for it */
        Delay(100);
    }
    return FALSE;
}

/* To the Shell, or in a requester when started from Workbench. fmt takes one
 * %ld or %s, as RawDoFmt. */
static void complain(const char *fmt, LONG arg)
{
    struct EasyStruct es = {sizeof(struct EasyStruct), 0, (UBYTE *)"amigentd", NULL, (UBYTE *)"OK"};
    struct Library *ib = (struct Library *)IntuitionBase;

    if (quiet)
        return;
    if (!from_wb) {
        PutStr("amigentd: ");
        VPrintf((STRPTR)fmt, &arg);
        PutStr("\n");
        return;
    }
    if (!ib && !(IntuitionBase = (struct IntuitionBase *)OpenLibrary("intuition.library", 36)))
        return;
    es.es_TextFormat = (UBYTE *)fmt;
    EasyRequestArgs(NULL, &es, NULL, &arg);
    if (!ib) {
        CloseLibrary((struct Library *)IntuitionBase);
        IntuitionBase = NULL;
    }
}

static void set_flight_file(const char *name)
{
    strncpy(flight_file, name, sizeof(flight_file) - 6);  /* room for ".new" */
    flight_file[sizeof(flight_file) - 6] = 0;
}

/* HANDSKEY: a Commodities key description; NONE (or nothing) for no hotkey. */
static void set_hands_key(const char *desc)
{
    strncpy(hands_key, desc, sizeof(hands_key) - 1);
    hands_key[sizeof(hands_key) - 1] = 0;
    if (!hands_key[0] || ((hands_key[0] & 0xDF) == 'N' && (hands_key[1] & 0xDF) == 'O' &&
                          (hands_key[2] & 0xDF) == 'N' && (hands_key[3] & 0xDF) == 'E' && !hands_key[4]))
        hands_key[0] = 0;
}

static void set_key_file(const char *name)
{
    strncpy(secret_file, name, sizeof(secret_file) - 1);
    secret_file[sizeof(secret_file) - 1] = 0;
}

/* The tool types of our icon, then those of any project icons we were started
 * with, later ones winning. */
static void tool_types(struct WBStartup *wb, UWORD *port)
{
    struct WBArg *arg = wb->sm_ArgList;
    struct DiskObject *icon;
    STRPTR v, *tt;
    LONG i, n;
    BPTR old;

    if (!(IconBase = OpenLibrary("icon.library", 36)))
        return;
    for (i = 0; i < wb->sm_NumArgs; i++, arg++) {
        old = CurrentDir(arg->wa_Lock);
        if ((icon = GetDiskObject(arg->wa_Name))) {
            tt = (STRPTR *)icon->do_ToolTypes;
            if ((v = FindToolType((CONST_STRPTR *)tt, "PORT")) && StrToLong(v, &n) > 0)
                *port = n;
            if (FindToolType((CONST_STRPTR *)tt, "SETUP"))
                setup_mode = TRUE;
            if (FindToolType((CONST_STRPTR *)tt, "QUIET"))
                quiet = TRUE;
            if (FindToolType((CONST_STRPTR *)tt, "TLSONLY"))
                tls_only = TRUE;
            if (FindToolType((CONST_STRPTR *)tt, "NOTEXT"))
                no_text = TRUE;
            if (FindToolType((CONST_STRPTR *)tt, "NODEBUG"))
                no_debug = TRUE;
            if (FindToolType((CONST_STRPTR *)tt, "ALLOWPOKE"))
                allow_poke = TRUE;
            if (FindToolType((CONST_STRPTR *)tt, "ALLOWDISKS"))
                allow_disks = TRUE;
            if ((v = FindToolType((CONST_STRPTR *)tt, "KEY")))
                set_key_file((const char *)v);
            if ((v = FindToolType((CONST_STRPTR *)tt, "FILEWAIT")) && StrToLong(v, &n) >= 0)
                file_wait = n < 0 ? 0 : n;
            if ((v = FindToolType((CONST_STRPTR *)tt, "FLIGHT")) && StrToLong(v, &n) >= 0)
                flight_secs = n < 0 ? 0 : n;
            if ((v = FindToolType((CONST_STRPTR *)tt, "FLIGHTSAVE")) && StrToLong(v, &n) >= 0)
                flight_save = n < 0 ? 0 : n;
            if ((v = FindToolType((CONST_STRPTR *)tt, "FLIGHTFILE")))
                set_flight_file((const char *)v);
            if ((v = FindToolType((CONST_STRPTR *)tt, "HANDSKEY")))
                set_hands_key((const char *)v);
            if ((v = FindToolType((CONST_STRPTR *)tt, "PRESENCE")) && StrToLong(v, &n) >= 0)
                presence_ms = n <= 0 ? 0 : (ULONG)n * 1000;
            if ((v = FindToolType((CONST_STRPTR *)tt, "CX_PRIORITY")) && StrToLong(v, &n) >= 0)
                cx_pri = n;
            FreeDiskObject(icon);
        }
        CurrentDir(old);
    }
    CloseLibrary(IconBase);
    IconBase = NULL;
}

/* FOLLOW pipe TO file: copy what a job writes into its pipe to a file, a piece at a
 * time with the file closed in between, so the PC can read it while the job runs
 * (a Shell redirection holds its file exclusively until the command ends). At the
 * end, file.rc (the job's return code, written by the job script) becomes
 * file.done, so the PC never sees "done" before the last piece. */
static int follow(const char *from, const char *to)
{
    UBYTE *buf = AllocVec(4096, MEMF_ANY);
    char *rc = AllocVec(strlen(to) + 8, MEMF_ANY), *done = AllocVec(strlen(to) + 8, MEMF_ANY);
    BPTR in = buf && rc && done ? Open(from, MODE_OLDFILE) : 0, out;
    LONG n, tries;

    if (!in) {
        FreeVec(buf);
        FreeVec(rc);
        FreeVec(done);
        return RETURN_FAIL;
    }
    strcpy(rc, to);
    strcpy(rc + strlen(rc) - 3, "rc");  /* x.out -> x.rc */
    strcpy(done, to);
    strcpy(done + strlen(done) - 3, "done");
    /* A pipe answers a read only when that much is there or the writer is done,
     * so a byte at a time (that costs little next to the job), and each line
     * goes out as soon as it is complete. */
    n = 0;
    for (;;) {
        LONG got = Read(in, buf + n, 1);

        if (got > 0)
            n++;
        if (n && (got <= 0 || buf[n - 1] == '\n' || n == 4096)) {
            for (tries = 0; tries < 250; tries++) {  /* the PC may be reading it: 5 s */
                if ((out = Open(to, MODE_READWRITE))) {
                    Seek(out, 0, OFFSET_END);
                    Write(out, buf, n);
                    Close(out);
                    break;
                }
                Delay(1);
            }
            n = 0;
        }
        if (got <= 0)
            break;
    }
    Close(in);
    for (tries = 0; tries < 1500; tries++) {  /* the script writes rc right after: 30 s */
        BPTR lock = Lock(rc, SHARED_LOCK);
        if (lock) {
            UnLock(lock);
            Rename(rc, done);
            break;
        }
        Delay(1);
    }
    FreeVec(buf);
    FreeVec(rc);
    FreeVec(done);
    return RETURN_OK;
}

int main(int argc, char **argv)
{
    LONG args[23] = {0};
    struct RDArgs *rda;
    UWORD port = DEFAULT_PORT;
    BOOL twin;
    int rc = RETURN_FAIL;
    LONG i, n;

    if (argc == 0) {  /* Workbench: argv is the WBStartup message */
        from_wb = TRUE;
        tool_types((struct WBStartup *)argv, &port);
    } else {
        rda = ReadArgs("PORT/K/N,SETUP/S,KEY/K,QUIET/S,TLSONLY/S,NOTEXT/S,NODEBUG/S,FOLLOW/K,TO/K,"
                       "ALLOWPOKE/S,EMU68JIT/K,SELFTEST/K,TRIAL/K,TRIALPORT/K/N,TRIALTLS/S,ALLOWDISKS/S,"
                       "FILEWAIT/K/N,FLIGHT/K/N,FLIGHTFILE/K,FLIGHTSAVE/K/N,HANDSKEY/K,PRESENCE/K/N,"
                       "CX_PRIORITY/K/N", args, NULL);
        if (!rda) {
            PrintFault(IoErr(), "amigentd");
            return RETURN_FAIL;
        }
        if (args[11] || args[12]) {
            const char *challenge = (const char *)(args[11] ? args[11] : args[12]);
            if (strlen(challenge) != 32 || strspn(challenge, "0123456789abcdef") != 32) {
                FreeArgs(rda);
                return RETURN_FAIL;
            }
            if (args[11]) {
                PutStr(TRIAL_TAG " ");
                PutStr(challenge);
                PutStr("\n");
                FreeArgs(rda);
                return RETURN_OK;
            }
            if (args[13])
                args[0] = args[13];  /* override PORT inherited from User-Startup */
            if (!args[0] || *(LONG *)args[0] < 1024 || *(LONG *)args[0] > 65534 ||
                *(LONG *)args[0] == DEFAULT_PORT || args[7] || args[8] || args[10]) {
                FreeArgs(rda);
                return RETURN_FAIL;
            }
            strcpy(trial, challenge);
        }
        if (args[7] && args[8]) {  /* a job's helper, not the daemon */
            rc = follow((const char *)args[7], (const char *)args[8]);
            FreeArgs(rda);
            return rc;
        }
        if (args[10]) {  /* a job's helper: JIT settings around a program */
            rc = emu68_cli((const char *)args[10]);
            FreeArgs(rda);
            return rc;
        }
        if (args[0])
            port = *(LONG *)args[0];
        setup_mode = !trial[0] && args[1] != 0;
        if (args[2])
            set_key_file((const char *)args[2]);
        quiet = trial[0] || args[3] != 0;
        tls_only = args[4] != 0 || (trial[0] && args[14]);
        no_text = args[5] != 0;
        no_debug = args[6] != 0;
        allow_poke = args[9] != 0;
        allow_disks = args[15] != 0;
        if (args[16])
            file_wait = *(LONG *)args[16] < 0 ? 0 : *(LONG *)args[16];
        if (args[17])
            flight_secs = *(LONG *)args[17] < 0 ? 0 : *(LONG *)args[17];
        if (args[18])
            set_flight_file((const char *)args[18]);
        if (args[19])
            flight_save = *(LONG *)args[19] < 0 ? 0 : *(LONG *)args[19];
        if (args[20])
            set_hands_key((const char *)args[20]);
        if (args[21])
            presence_ms = *(LONG *)args[21] <= 0 ? 0 : (ULONG)*(LONG *)args[21] * 1000;
        if (args[22])
            cx_pri = *(LONG *)args[22];
        FreeArgs(rda);
    }

    server = FindTask(NULL);
    find_self(argc, argv);
    cpu_cache = SysBase->AttnFlags & (AFF_68040 | AFF_68060) ? 2 :
                SysBase->AttnFlags & (AFF_68020 | AFF_68030) ? 1 : 0;
    SetTaskPri(server, 2);
    /* No "insert volume" requesters: nobody may be at the Amiga to answer one,
     * and it would hold up the command, a file transfer or the whole daemon.
     * A missing volume is an error instead. Our processes and every command
     * they run inherit it; the Shell gets its own setting back at the end. */
    old_window = ((struct Process *)server)->pr_WindowPtr;
    ((struct Process *)server)->pr_WindowPtr = (APTR)-1;
    for (i = 0; i < PENDING; i++)
        pend[i].fd = -1;
    InitSemaphore(&picture);
    InitSemaphore(&replacing);
    IntuitionBase = (struct IntuitionBase *)OpenLibrary("intuition.library", 37);
    GfxBase = (struct GfxBase *)OpenLibrary("graphics.library", 37);
    KeymapBase = OpenLibrary("keymap.library", 37);
    if (!IntuitionBase || !GfxBase || !KeymapBase) {
        complain("needs OS 2.04 or newer", 0);
        goto out;
    }
    os39 = GfxBase->LibNode.lib_Version >= 39;
    CyberGfxBase = OpenLibrary("cybergraphics.library", 40);  /* only with RTG */
    tables_init();
    raw_burst = (SysBase->AttnFlags & AFF_68040) && emu68_present();
    if (!trial[0])
        zz_open();  /* a ZZ9000 looks at its own screen */
    if (!(SocketBase = wait_for("bsdsocket.library", 4)))
        goto out;
    timer_port = CreateMsgPort();
    timer_io = (struct timerequest *)CreateIORequest(timer_port, sizeof(*timer_io));
    if (!timer_io || OpenDevice("timer.device", UNIT_MICROHZ, (struct IORequest *)timer_io, 0)) {
        if (timer_io)
            DeleteIORequest((struct IORequest *)timer_io);
        timer_io = NULL;
        complain("cannot open %s", (LONG)"timer.device");
        goto out;
    }
    TimerBase = timer_io->tr_node.io_Device;
    start_ms = now_ms();
    input_port = CreateMsgPort();
    if (!input_port) {
        complain("out of memory", 0);
        goto out;
    }
    input_io = (struct IOStdReq *)CreateIORequest(input_port, sizeof(*input_io));
    if (!input_io || OpenDevice("input.device", 0, (struct IORequest *)input_io, 0)) {
        if (input_io)
            DeleteIORequest((struct IORequest *)input_io);
        input_io = NULL;
        complain("cannot open %s", (LONG)"input.device");
        goto out;
    }
    probe_sig = AllocSignal(-1);  /* without it there are no probes, nothing else lacks */
    cpu_free = AllocSignal(-1);  /* without it rests just last longer */
    if ((chan_gone = AllocSignal(-1)) < 0 || (reader_gone = AllocSignal(-1)) < 0) {
        complain("out of signals", 0);
        goto out;
    }
    reader = (struct Task *)CreateNewProcTags(NP_Entry, (ULONG)reader_main,
                                              NP_Name, (ULONG)"amigentd reader",
                                              NP_Priority, -1, NP_StackSize, 16384, TAG_END);
    if (!reader) {
        complain("out of memory", 0);
        goto out;
    }
    Forbid();
    twin = port == DEFAULT_PORT && FindPort("AMIGENT");  /* siblings take a PORT of their own */
    Permit();
    if (twin || !listen_on(port)) {
        complain("cannot listen on port %ld.\nIf amigentd runs already, double-click\n"
                 "Amigent-Update to replace it.", port);
        goto out;
    }
    plain_port = port;
    if (!trial[0]) {
        finder_open(port);
        rexx_open(port);
        if (!(LayersBase = OpenLibrary("layers.library", 37)))
            no_text = TRUE;
        if (!rexx_name[0] || !strcmp(rexx_name, "AMIGENT"))  /* the first amigentd, not a second copy */
            keep_open();
        hooks_start();
        cx_open();
        watch_start();
    }
    Forbid();
    children++;
    Permit();
    if ((tls_task = (struct Task *)CreateNewProcTags(NP_Entry, (ULONG)tls_main,
                                                     NP_Name, (ULONG)"amigentd tls listener",
                                                     NP_Priority, 0, NP_StackSize, 32768, TAG_END)))
        Signal(tls_task, SIGBREAKF_CTRL_F);
    else {
        Forbid();
        children--;
        Permit();
    }
    if (!trial[0] && flight_secs) {  /* the flight recorder, see FLIGHT */
        struct Process *fp;

        if (flight_secs > 3600)
            flight_secs = 3600;
        if ((fl_ring = keep ? &keep->ring : AllocVec(sizeof(*fl_ring), MEMF_ANY | MEMF_CLEAR))) {
            Forbid();
            children++;
            Permit();
            fp = CreateNewProcTags(NP_Entry, (ULONG)flight_main, NP_Name, (ULONG)"amigentd flight",
                                   NP_Priority, 30, NP_StackSize, 8192, NP_WindowPtr, -1, TAG_END);
            if (fp) {
                flight_task = &fp->pr_Task;
                Signal(flight_task, SIGBREAKF_CTRL_F);
            } else {
                Forbid();
                children--;
                Permit();
                if (!keep)
                    FreeVec(fl_ring);
                fl_ring = NULL;
            }
        }
    }
    if (setup_mode && !from_wb && !quiet)
        PutStr("amigentd: SETUP mode, waiting for amigent-setup\n");
    serve();
    rc = RETURN_OK;

out:
    if (client >= 0 || input_io)
        drop_client();
    for (i = 0; i < PENDING; i++)
        if (pend[i].fd >= 0)
            close_pending(i);
    if (listener >= 0)
        CloseSocket(listener);
    if (finder >= 0)
        CloseSocket(finder);
    /* Channels and runners run our code: wait until the last one is gone. */
    for (;;) {
        Forbid();
        for (i = 0; i < CHANNEL_SLOTS; i++)
            if (chans[i].proc)
                Signal(&chans[i].proc->pr_Task, SIGBREAKF_CTRL_C);
        if (flight_task)
            Signal(flight_task, SIGBREAKF_CTRL_C);
        stop_tls();
        n = children;
        Permit();
        if (!n)
            break;
        Wait(1UL << chan_gone);
    }
    if (!trial[0])
        hooks_stop();  /* no channel looks at the text any more */
    Forbid();
    if (!keep)
        FreeVec(fl_ring);  /* the sampler and its file helper are gone */
    fl_ring = NULL;
    FreeVec(fl_before);
    fl_before = NULL;
    Permit();
    keep_close();  /* hooks and the flight recorder are gone; see above */
    traces_off();
    z_free(frame_z);
    cx_close();
    hw_release();
    if (input_io)
        watch_stop();
    if (LayersBase)
        CloseLibrary(LayersBase);
    rexx_close();
    if (chan_gone >= 0)
        FreeSignal(chan_gone);
    if (probe_sig >= 0)
        FreeSignal(probe_sig);
    if (reader) {
        reader_quit = TRUE;
        SetTaskPri(reader, 2);  /* a busy program must not keep it, and us, from ending */
        Signal(reader, SIGBREAKF_CTRL_C);
        Wait(1UL << reader_gone);
    }
    if (cpu_free >= 0)
        FreeSignal(cpu_free);
    if (reader_gone >= 0)
        FreeSignal(reader_gone);
    ((struct Process *)server)->pr_WindowPtr = old_window;
    notice_close();
    free_frame();
    free_planar();
    if (input_io) {
        CloseDevice((struct IORequest *)input_io);
        DeleteIORequest((struct IORequest *)input_io);
    }
    if (input_port)
        DeleteMsgPort(input_port);
    if (timer_io) {
        CloseDevice((struct IORequest *)timer_io);
        DeleteIORequest((struct IORequest *)timer_io);
    }
    if (timer_port)
        DeleteMsgPort(timer_port);
    if (SocketBase) CloseLibrary(SocketBase);
    zz_close();
    if (CyberGfxBase) CloseLibrary(CyberGfxBase);
    if (KeymapBase) CloseLibrary(KeymapBase);
    if (GfxBase) CloseLibrary((struct Library *)GfxBase);
    if (IntuitionBase) CloseLibrary((struct Library *)IntuitionBase);
    return rc;
}
