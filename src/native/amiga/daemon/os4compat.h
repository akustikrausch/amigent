/* AmigaOS 4 native build of amigentd: glue between the classic library calls
 * this file makes and OS4's interfaces.
 *
 * Built with ppc-amigaos-gcc -D__USE_INLINE__, every library call goes through
 * an interface (IIntuition->OpenWindow ...). amigentd keeps its library bases
 * as it always did, some of them per process (bsdsocket.library, whose base
 * belongs to the process that opened it). So instead of a global interface
 * pointer per library, each IFoo below asks os4_iface() for the interface of
 * the base in scope: the global one, or a local SocketBase that shadows it.
 * The interface is fetched on first use and dropped when the base is closed.
 *
 * Included after all proto headers, since it redefines the interface names
 * the inline macros expand to. */
#ifndef AMIGENT_OS4COMPAT_H
#define AMIGENT_OS4COMPAT_H

#ifdef __amigaos4__

#include <exec/exec.h>
#include <interfaces/exec.h>
#include <dos/obsolete.h>  /* DeleteFile, Seek, Examine... by their old names */

APTR os4_iface(struct Library *base);
void os4_close_library(struct Library *base);
BOOL os4_readable(ULONG at, ULONG n);

/* exec and dos come from the startup code (IExec, IDOS); the rest follow
 * their bases. */
#undef IIntuition
#define IIntuition ((struct IntuitionIFace *)os4_iface((struct Library *)IntuitionBase))
#undef IGraphics
#define IGraphics ((struct GraphicsIFace *)os4_iface((struct Library *)GfxBase))
#undef IKeymap
#define IKeymap ((struct KeymapIFace *)os4_iface(KeymapBase))
#undef ICyberGfx
#define ICyberGfx ((struct CyberGfxIFace *)os4_iface(CyberGfxBase))
#undef ISocket
#define ISocket ((struct SocketIFace *)os4_iface(SocketBase))
#undef IIcon
#define IIcon ((struct IconIFace *)os4_iface(IconBase))
#undef IRexxSys
#define IRexxSys ((struct RexxSysIFace *)os4_iface((struct Library *)RexxSysBase))
#undef ILayers
#define ILayers ((struct LayersIFace *)os4_iface(LayersBase))
#undef ICommodities
#define ICommodities ((struct CommoditiesIFace *)os4_iface(CxBase))
#undef ITimer
#define ITimer ((struct TimerIFace *)os4_iface((struct Library *)TimerBase))
/* IAmiSSLMaster is defined next to the AmiSSL headers in amigentd.c; IAmiSSL
 * is a real global, handed out by OpenAmiSSLTags(). */

/* Fields and constants OS4 renamed. */
#define dol_Task dol_Port
#define cli_CommandDir cli_PathList
#define pr_HomeDir pr_ProgramDir
#define FileLock Lock
#define DE_MEMBUFTYPE DE_BUFMEMTYPE
#define DE_BOOTBLOCKS DE_BOOTSECS

#undef CloseLibrary
#define CloseLibrary(base) os4_close_library((struct Library *)(base))

#endif /* __amigaos4__ */
#endif
