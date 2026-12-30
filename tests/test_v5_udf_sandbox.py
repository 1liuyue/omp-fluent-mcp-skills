"""D2 offline adversarial vectors. No generated library is executed."""
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
from struct import pack_into
import tempfile
import unittest
from unittest.mock import Mock, patch

from omp_platform.udf import (
    UdfAbiProfile, UdfError, UdfLifecycle, UdfState, audit_binary, audit_expanded_c_ast,
    audit_source, preprocess_source, promote_udf, resolve_preprocessor, validate_build_path,
    verify_and_load_promoted_udf, verify_reopened_udf_hooks,
)
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from pyfluent_mcp_compat.server import OmpMcpServer
from tests.workstation import isolated_workstation

HEADER = '#include "udf.h"\n'
SOURCE = HEADER + "DEFINE_SOURCE(heat,c,t,jac,row){jac[row]=0;return 1;}"
PROPERTY = HEADER + "DEFINE_PROPERTY(rho,c,t){return C_T(c,t);}"
PROFILE = HEADER + "DEFINE_PROFILE(feed,t,i){face_t f;begin_f_loop(f,t){F_PROFILE(f,t,i)=1;}end_f_loop(f,t)}"
HOOK = ("heat", "DEFINE_SOURCE", "gas")
WIN = UdfAbiProfile.fluent_242("windows")
LINUX = UdfAbiProfile.fluent_242("linux")


def pe(provider="msvcrt.dll", symbol="sqrt", *, delay=False, ordinal=False, rwx=False, tls=False, forward=False):
    """Single PE32+ section with a real hint/name table, INT and IAT."""
    data = bytearray(0x800)
    data[:2] = b"MZ"
    pack_into("<I", data, 60, 0x80)
    pack_into("<4sHHIIIHH", data, 0x80, b"PE\0\0", 0x8664, 1, 0, 0, 0, 240, 0x2022)
    opt = 0x98
    pack_into("<H", data, opt, 0x20B)
    pack_into("<QII", data, opt + 24, 0x180000000, 0x1000, 0x200)
    pack_into("<II", data, opt + 56, 0x2000, 0x200)
    pack_into("<I", data, opt + 108, 16)
    pack_into("<8sIIIIIIHHI", data, opt + 240, b".rdata", 0x600, 0x1000, 0x600, 0x200,
              0, 0, 0, 0, 0xE0000040 if rwx else 0x40000040)
    directory = opt + 112
    if delay:
        pack_into("<II", data, directory + 13 * 8, 0x1000, 64)
        pack_into("<8I", data, 0x200, 1, 0x1080, 0x10A0, 0x1100, 0x10C0, 0, 0, 0)
    else:
        pack_into("<II", data, directory + 8, 0x1000, 40)
        pack_into("<5I", data, 0x200, 0x10C0, 0, 0, 0x1080, 0x1100)
    pack_into("<32s", data, 0x280, provider.encode())
    for offset in (0x2C0, 0x300):
        pack_into("<Q", data, offset, (1 << 63) + 1 if ordinal else 0x1140)
    pack_into("<H64s", data, 0x340, 1, symbol.encode())
    if tls:
        pack_into("<II", data, directory + 72, 0x1200, 40)
        pack_into("<QQ", data, 0x418, 0x180001220, 0x180001280)
    if forward:
        pack_into("<II", data, directory, 0x1300, 0x100)
        pack_into("<IIHH7I", data, 0x500, 0, 0, 0, 0, 0x1080, 1, 1, 1, 0x1340, 0x1350, 0x1360)
        pack_into("<I", data, 0x540, 0x1380)
        pack_into("<I", data, 0x550, 0x1142)
        pack_into("<32s", data, 0x580, b"msvcrt.system")
    return bytes(data)


def elf(provider="libm.so.6", symbol="sqrt", *, rwx=False, constructor=None):
    data = bytearray(0x600)
    names = ["", ".shstrtab", ".dynstr", ".dynsym", ".dynamic"]
    if constructor:
        names.append(constructor)
    pack_into("<16sHHIQQQIHHHHHH", data, 0, b"\x7fELF\x02\x01\x01", 3, 62, 1, 0, 64, 0x400, 0,
              64, 56, 2, 64, len(names), 1)
    pack_into("<IIQQQQQQ", data, 64, 1, 7 if rwx else 5, 0, 0, 0, len(data), len(data), 4096)
    pack_into("<IIQQQQQQ", data, 120, 2, 4, 0x280, 0x280, 0, 96, 96, 8)
    labels = ("\0".join(names) + "\0").encode()
    strings = f"\0{provider}\0{symbol}\0".encode()
    data[0x100:0x100 + len(labels)] = labels
    data[0x180:0x180 + len(strings)] = strings
    pack_into("<IBBHQQ", data, 0x218, strings.index(symbol.encode()), 18, 0, 0, 0, 0)
    pack_into("<12Q", data, 0x280, 1, 1, 5, 0x180, 6, 0x200, 10, len(strings), 11, 24, 0, 0)
    for i, name in enumerate(names[1:], 1):
        kind, off, size, link, step = [
            (3, 0x100, len(labels), 0, 0), (3, 0x180, len(strings), 0, 0),
            (11, 0x200, 48, 2, 24), (6, 0x280, 96, 2, 16), (14, 0x300, 8, 0, 8),
        ][i - 1]
        pack_into("<IIQQQQIIQQ", data, 0x400 + 64 * i, labels.index(name.encode()), kind, 2, off, off,
                  size, link, 0, 8, step)
    return bytes(data)


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.root / "work/udf/test.c"
        self.src.parent.mkdir(parents=True)

    def source(self, text):
        self.src.write_bytes(text.encode())
        return audit_source(self.src)

    def denied(self, text, code=None):
        result = self.source(text)
        self.assertEqual(result.verdict, Verdict.FAIL, text)
        if code:
            self.assertIn(code, result.violations)

    def test_D2_01_controlled_regular_source(self):
        for suffix in (".so", ".dll", ".dylib", ".obj"):
            path = self.src.with_suffix(suffix)
            path.write_bytes(b"external")
            self.assertIn("S2_EXTERNAL_BINARY_DENIED", audit_source(path).violations)
            with self.assertRaisesRegex(UdfError, "S2_EXTERNAL_BINARY_DENIED"):
                promote_udf(self.root, path, expected_hooks=[HOOK], profile=WIN)
        self.src.write_bytes(b"\xff")
        self.assertIn("S2_INVALID_UTF8", audit_source(self.src).violations)
        self.src.write_bytes(SOURCE.encode())
        alias = self.src.with_name("alias.c")
        alias.hardlink_to(self.src)
        self.assertEqual(audit_source(self.src).verdict, Verdict.FAIL)
        alias.unlink()
        try:
            alias.symlink_to(self.src)
        except OSError:
            return  # Windows may deny creation without Developer Mode
        self.assertEqual(audit_source(alias).verdict, Verdict.FAIL)

    def test_D2_02_parse_errors_and_missing_tokens(self):
        for bad in ("static int f(){return 1}", "static int f(){int x=;}", "static double f( {"):
            self.denied(bad, "S2_AST_PARSE_ERROR")
            self.assertIn("S2_AST_PARSE_ERROR", audit_expanded_c_ast(bad).violations)

    def test_D2_03_header_closure(self):
        for name in ("stdio.h", "stdlib.h", "windows.h", "unistd.h", "winsock2.h", "sys/socket.h"):
            self.denied(f"#include <{name}>\n" + SOURCE)
        for name in ("../udf.h", r"..\udf.h", "/udf.h", "math.h"):
            self.denied(f'#include "{name}"\n' + SOURCE)
        self.assertFalse(self.source("#include <math.h>\n#include <float.h>\n" + SOURCE).violations)

    def test_D2_04_preprocessor(self):
        for directive in ("#pragma once", "#error no", "#line 12", "#include_next <math.h>",
                          "#define F sys##tem", "#define F(...) __VA_ARGS__", "#define F(x) x", "%:include <stdio.h>"):
            self.denied(directive + "\n" + SOURCE)

    def test_D2_05_extern_and_assembly(self):
        for prefix in ("extern int x;", "extern double foo(int);", 'static int f(){__asm__("x");}'):
            self.denied(prefix + "\n" + SOURCE)
            self.assertEqual(audit_expanded_c_ast(prefix).verdict, Verdict.FAIL)

    def test_D2_06_pointer_forgery(self):
        for expr in ("((void(*)(void))0x1234)()", "(char*)0x1000", "(int*)1", "(*ptr)()"):
            self.denied(f"static int f(){{{expr};return 0;}}")

    def test_D2_07_calls(self):
        for fn in ("system popen _popen fopen freopen open remove rename execve _spawnl fork CreateProcessW "
                   "LoadLibraryA GetProcAddress dlopen dlsym socket connect WSAStartup WinExec ShellExecuteA "
                   "getenv putenv setjmp longjmp signal exit abort unknown_call").split():
            self.denied(f"static int f(){{return {fn}();}}")

    def test_D2_08_scope_and_whitelist(self):
        for body in ("int g;", "static int g;", "int f(){return 0;}", "DEFINE_INIT(init,d){}",
                     "static int f(){static int state;return ++state;}",
                     "static void helper(int *x){x[0]=1;}", "static int f(){int g(){return 1;}return 0;}"):
            self.denied(body)
        legal = "#define SCALE 2.0\nstatic double sq(double a){return a*a;}\n"
        for src in (PROFILE, PROPERTY, SOURCE.replace("return 1", "const real a=1;return sq(a)*SCALE")):
            self.assertEqual(self.source(legal + src).verdict, MECHANICAL_MAX_VERDICT)

    def test_D2_09_binding(self):
        for write in ("", "jac[0]=0;", "dS[eqn]=1;", "jac[row]+=1;", "jac[row]==0;",
                      "row++;jac[row]=0;", "{int row=0;jac[row]=1;}", "if(c)jac[row]=1;",
                      "(row)++;jac[row]=0;", "jac[row]=({return 0;1;});", "jac[row+1]=0;jac[row]=0;"):
            self.denied(SOURCE.replace("jac[row]=0;", write), "S2_DEFINE_SOURCE_MISSING_DS")

    def test_D2_10_if_and_early_return(self):
        for body in ("if(c)return 2;jac[row]=0;", "if(c)jac[row]=0;else return 0;",
                     "if(c){if(row)jac[row]=0;}else jac[row]=1;"):
            self.denied(SOURCE.replace("jac[row]=0;", body), "S2_DEFINE_SOURCE_MISSING_DS")
        for body in ("if(c){jac[row]=1;return 2;}jac[row]=0;", "if(c)jac[row]=1;else jac[row]=0;"):
            self.assertFalse(self.source(SOURCE.replace("jac[row]=0;", body)).violations)

    def test_D2_11_switch(self):
        for cases in ("case 1:jac[row]=0;break;", "case 1:break;default:jac[row]=1;",
                      "case 1:return 0;default:jac[row]=1;"):
            self.denied(SOURCE.replace("jac[row]=0;", "switch(c){" + cases + "}"), "S2_DEFINE_SOURCE_MISSING_DS")
        self.assertFalse(self.source(SOURCE.replace("jac[row]=0;", "switch(c){case 1:case 2:jac[row]=0;"
                                                   "break;default:jac[row]=1;}")).violations)

    def test_D2_12_preprocessor_required(self):
        with self.assertRaisesRegex(UdfError, "UDF_PREPROCESSOR_UNAVAILABLE"):
            preprocess_source(SOURCE, tool=self.root / "absent")
        with self.assertRaisesRegex(UdfError, "S2_PREPROCESSOR_DENIED"):
            preprocess_source('#include "../secret.h"')

    def test_D2_13_token_paste(self):
        self.check_expansion("#define BAD sys##tem\n", "BAD")

    def test_D2_14_nested_macros(self):
        self.check_expansion("#define CAT(a,b) a##b\n#define CAT2(a,b) CAT(a,b)\n", "CAT2(s,ystem)")

    def test_D2_15_variadic(self):
        self.check_expansion("#define F(...) __VA_ARGS__\n", "F(system)")

    def check_expansion(self, definitions, call):
        raw = definitions + 'static int probe(){return ' + call + '("x");}'
        self.denied(raw, "S2_PREPROCESSOR_DENIED")
        with self.assertRaisesRegex(UdfError, "S2_UNSAFE_SYNTAX"):
            preprocess_source(raw)

    def test_D2_16_real_expansion_and_config(self):
        if os.name == "nt":
            root = os.environ.get("AWP_ROOT242")
            bundled = Path(root) / "fluent/ntbin/clang/bin/clang-cl.exe" if root else None
            if bundled and bundled.is_file():
                self.assertEqual(resolve_preprocessor(), bundled.resolve())
            else:
                resolved = resolve_preprocessor()
                self.assertEqual(resolved.name.lower(), "clang-cl.exe")
                self.assertTrue(resolved.is_file())
        for src in (PROFILE, PROPERTY, SOURCE):
            unit = preprocess_source(src)
            self.assertNotIn("DEFINE_", unit.expanded_source)
            self.assertTrue(unit.entries)
            self.assertEqual(unit.expanded_sha256, sha256(unit.expanded_source.encode()).hexdigest())
            self.assertRegex(unit.preprocessor_config_sha256, r"^[a-f0-9]{64}$")
            self.assertEqual(unit.source_sha256, sha256(src.encode()).hexdigest())
        changed = preprocess_source("#define FACTOR 2\n" + SOURCE)
        self.assertNotEqual(unit.preprocessor_config_sha256, changed.preprocessor_config_sha256)

    def binary(self, raw, profile):
        path = self.root / ("fixture.dll" if profile == WIN else "fixture.so")
        path.write_bytes(raw)
        return audit_binary(path, profile)

    def test_D2_17_explicit_abi(self):
        with self.assertRaisesRegex(UdfError, "UDF_ABI_PROFILE_MISSING"):
            self.binary(pe(), None)
        wrong = UdfAbiProfile("windows", frozenset({("msvcrt.dll", "sqrt", "other")}))
        with self.assertRaisesRegex(UdfError, "UDF_IMPORT_DENIED"):
            self.binary(pe(), wrong)

    def test_D2_18_pe_imports(self):
        self.assertEqual(self.binary(pe(), WIN).imports, (("msvcrt.dll", "sqrt", ""),))
        for lib, symbol in (("msvcrt.dll", "system"), ("kernel32.dll", "CreateProcessA"), ("ws2_32.dll", "connect")):
            with self.assertRaisesRegex(UdfError, "UDF_IMPORT_DENIED"):
                self.binary(pe(lib, symbol), WIN)

    def test_D2_19_pe_delay_and_ordinal(self):
        self.assertEqual(self.binary(pe(delay=True), WIN).imports, (("msvcrt.dll", "sqrt", ""),))
        with self.assertRaisesRegex(UdfError, "UDF_IMPORT_DENIED"):
            self.binary(pe(symbol="system", delay=True), WIN)
        for delay in (True, False):
            with self.assertRaisesRegex(UdfError, "UDF_ORDINAL_DENIED"):
                self.binary(pe(ordinal=True, delay=delay), WIN)

    def test_D2_20_pe_tls_forwarders_rwx_and_damage(self):
        for raw, reason in ((pe(tls=True), "TLS"), (pe(forward=True), "FORWARDER"),
                            (pe(rwx=True), "RWX"), (pe()[:150], "MALFORMED")):
            with self.assertRaisesRegex(UdfError, reason):
                self.binary(raw, WIN)

    def test_D2_21_elf_dynamic(self):
        self.assertEqual(self.binary(elf(), LINUX).imports, (("libm.so.6", "sqrt", ""),))
        with self.assertRaisesRegex(UdfError, "UDF_PROVIDER_DENIED"):
            self.binary(elf("libc.so.6", "fopen"), LINUX)
        with self.assertRaisesRegex(UdfError, "UDF_IMPORT_DENIED"):
            self.binary(elf(symbol="fopen"), LINUX)

    def test_D2_22_elf_segments_and_damage(self):
        for name in (".init_array", ".fini_array"):
            with self.assertRaisesRegex(UdfError, "UDF_CONSTRUCTOR_DENIED"):
                self.binary(elf(constructor=name), LINUX)
        with self.assertRaisesRegex(UdfError, "UDF_RWX_DENIED"):
            self.binary(elf(rwx=True), LINUX)
        with self.assertRaisesRegex(UdfError, "UDF_BINARY_MALFORMED"):
            self.binary(elf()[:64], LINUX)

    def test_D2_23_path_limits(self):
        for path in ("x" * 181, "space here", "中文"):
            with self.assertRaisesRegex(UdfError, "S2_BUILD_PATH_INVALID"):
                validate_build_path(self.root / path)

    def test_D2_24_isolation_required(self):
        self.source(SOURCE)
        flow = UdfLifecycle()
        with patch("omp_platform.udf.preprocess.build_minimal_env", return_value=None):
            with self.assertRaisesRegex(UdfError, "UDF_SANDBOX_UNAVAILABLE"):
                flow.promote(self.root, self.src, expected_hooks=[HOOK], profile=WIN)
        self.assertEqual(flow.state, UdfState.REJECTED)
        self.assertFalse((self.root / "inputs").exists())
        with self.assertRaisesRegex(UdfError, "UDF_INVALID_TRANSITION"):
            flow.load(lambda path: True)

    def promote(self):
        self.source(SOURCE)
        flow = UdfLifecycle()
        att = flow.promote(self.root, self.src, expected_hooks=[HOOK], profile=WIN if os.name == "nt" else LINUX)
        self.assertEqual(flow.state, UdfState.PROMOTED)
        return flow, att

    def test_D2_25_real_build_and_immutable_promotion(self):
        flow, att = self.promote()
        folder = att.binary_path.parent
        self.assertEqual(folder.parent, self.root / "inputs/udf")
        self.assertEqual(att.expanded_sha256, sha256((folder / "unit.i").read_bytes()).hexdigest())
        self.assertEqual(att.source_sha256, sha256(self.src.read_bytes()).hexdigest())
        self.assertEqual(att.binary_sha256, sha256(att.binary_path.read_bytes()).hexdigest())
        self.assertEqual(att.exports, ("heat",))
        self.assertEqual(json.loads((folder / "attestation.json").read_text()),
                         json.loads(json.dumps(asdict(att), default=str)))
        loader = Mock(return_value=True)
        flow.load(loader)
        loader.assert_called_once_with(att.binary_path)
        self.assertEqual(flow.state, UdfState.LOAD_VERIFIED)
        self.assertEqual(flow.verify_hooks(lambda: [HOOK]).verdict, MECHANICAL_MAX_VERDICT)
        self.assertEqual(flow.state, UdfState.HOOK_VERIFIED)
        with self.assertRaisesRegex(UdfError, "UDF_ALREADY_PROMOTED"):
            self.promote()
        self.assertEqual(sha256(att.binary_path.read_bytes()).hexdigest(), att.binary_sha256)

    def test_D2_26_mcp(self):
        self.enterContext(isolated_workstation(self.root))
        server = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root])
        self.assertEqual(len(server.list_tools()), 31)
        for src in (SOURCE, SOURCE.replace("return 1", 'system("x");return 1'), "#include <stdio.h>\n",
                    SOURCE.replace("jac[row]=0;", ""), "static void f(){"):
            self.source(src)
            result = server.call_tool("udf_audit", {"source_path": str(self.src)})
            self.assertEqual(result["status"], "ok")
            self.assertIs(result["ast_sandbox_ready"], True)
            self.assertEqual(result["audit_stage"], "ast_sandbox_v1")
            self.assertEqual(result["source_sha256"], sha256(src.encode()).hexdigest())
            self.assertEqual(result["verdict"], (MECHANICAL_MAX_VERDICT if src == SOURCE else Verdict.FAIL).value)
            self.assertEqual(bool(result["violations"]), src != SOURCE)
        dll = self.src.with_suffix(".dll")
        dll.write_bytes(pe())
        self.assertEqual(server.call_tool("udf_audit", {"source_path": str(dll)})["error_code"], "binary_udf_forbidden")

    def test_RED_01_one_byte_never_reaches_loader_hooks_or_solve(self):
        flow, att = self.promote()
        manifest = att.binary_path.with_name("attestation.json")
        original = (asdict(att), manifest.read_bytes())
        data = bytearray(att.binary_path.read_bytes())
        data[-1] ^= 1
        att.binary_path.chmod(0o600)
        att.binary_path.write_bytes(data)
        load, hook, solve = Mock(return_value=True), Mock(), Mock()
        with self.assertRaisesRegex(UdfError, "UDF_BINARY_TAMPERED"):
            verify_and_load_promoted_udf(att, att.binary_path, load)
            hook()
            solve()
        with self.assertRaisesRegex(UdfError, "UDF_BINARY_TAMPERED"):
            flow.load(load)
        self.assertEqual(flow.state, UdfState.REJECTED)
        self.assertEqual((load.call_count, hook.call_count, solve.call_count), (0, 0, 0))
        self.assertEqual((asdict(att), manifest.read_bytes()), original)

    def test_RED_02_H0_to_H9(self):
        other = ("wall", "DEFINE_PROFILE", "solid")
        expected = [HOOK, other]
        cases = [expected, expected[::-1], [], [HOOK], [("renamed", *HOOK[1:]), other],
                 [*expected, HOOK], [*expected, ("extra", *HOOK[1:])],
                 [(*HOOK[:2], "solid"), (*other[:2], "gas")],
                 [(HOOK[0], "DEFINE_PROPERTY", HOOK[2]), other], None]
        for i, hooks in enumerate(cases):
            with self.subTest(case=f"H{i}"):
                result = verify_reopened_udf_hooks(expected, lambda: hooks)
                if i < 2:
                    self.assertEqual(result.verdict, MECHANICAL_MAX_VERDICT)
                    self.assertIsNone(result.error_code)
                else:
                    self.assertEqual(result.error_code, "UDF_HOOK_UNREADABLE" if i == 9 else "UDF_HOOK_DRIFT")
                    self.assertEqual(result.verdict, Verdict.UNKNOWN if i == 9 else Verdict.FAIL)
        result = verify_reopened_udf_hooks(expected, Mock(side_effect=OSError))
        self.assertEqual((result.verdict, result.error_code), (Verdict.UNKNOWN, "UDF_HOOK_UNREADABLE"))
        self.assertEqual(verify_reopened_udf_hooks([HOOK, HOOK], lambda: [HOOK]).verdict, Verdict.FAIL)
