"""SSL_accept failure keeps SSL_get_error and the OpenSSL queue.

This is the source of the record. It does not perform a handshake.
"""

from pathlib import Path

DAEMON = Path(__file__).resolve().parents[1] / "src/native/amiga/daemon/amigentd.c"


def test_accept_failure_keeps_the_openssl_error():
    text = DAEMON.read_text(encoding="utf-8")
    failed = text[text.index("static void note_accept_failure"):text.index("static void pump(")]
    body = text[text.index("static void pump("):text.index("static void AMIGENT_SAVEDS pump_main")]
    kept = text[text.index("static void tls_keep_accept_error"):text.index("#define TLS_FILE ")]
    assert failed.index("SSL_get_error") < failed.index("ERR_get_error")
    assert failed.index("ERR_get_error") < failed.index("ERR_error_string_n")
    assert body.index("SSL_accept") < body.index("note_accept_failure")
    assert 'mon_say(\'E\', "TLS accept:"' in kept
    assert '"T:amigent-tls.err"' in kept


def test_both_68k_compilers_have_the_calls():
    """vbcc builds the programs that ship, gcc checks them in CI: each has its own stubs."""
    text = DAEMON.read_text(encoding="utf-8")
    vbcc, gcc = text[text.index("LONG __OpenAmiSSLTags("):text.index("#define AMISSLMASTER_MIN_VERSION")].split("#else", 1)
    for name, offset in (("SSL_get_error", 8880), ("ERR_get_error", 3960), ("ERR_error_string_n", 4026)):
        assert f"#define {name}(" in vbcc and f"jsr\\t-{offset}(a6)" in vbcc
        assert f"#define {name}(" in gcc and f"({offset}, " in gcc
