// Headless Ghidra post-script.
//   DecompileDump.java <out>          decompile every function into one text file
//   DecompileDump.java <out> <addr>   decompile the function at/containing addr, creating it if needed
// Before dumping, it creates functions Ghidra's analysis missed: code that is referenced (directly, or
// through a pointer literal such as an ARM literal pool) but belongs to no function. In stripped binaries
// that is typically main, which is only ever passed as a pointer to __libc_start_main.
// After each function it lists the global data the function references, with the actual bytes.
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Data;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionIterator;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.listing.InstructionIterator;
import ghidra.program.model.listing.Listing;
import ghidra.program.model.mem.Memory;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.symbol.Reference;
import ghidra.program.model.symbol.Symbol;
import ghidra.program.model.symbol.SymbolIterator;
import ghidra.program.model.symbol.SymbolTable;

import java.io.FileWriter;
import java.io.PrintWriter;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

public class DecompileDump extends GhidraScript {
    static final int MAX_REFS = 24;
    static final int MAX_BYTES = 64;
    static final int MAX_CREATED = 400;

    private DecompInterface dec;

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        String out = args[0];
        dec = new DecompInterface();
        // Use the program's decompiler options (as the GUI does): among them "respect read-only memory",
        // which folds PC-relative literal-pool loads into real addresses, strings and constants.
        ghidra.app.decompiler.DecompileOptions opts = new ghidra.app.decompiler.DecompileOptions();
        opts.grabFromProgram(currentProgram);
        opts.setRespectReadOnly(true);
        dec.setOptions(opts);
        dec.openProgram(currentProgram);
        try (PrintWriter w = new PrintWriter(new FileWriter(out))) {
            w.println("// program: " + currentProgram.getName() + " language: "
                    + currentProgram.getLanguageID() + " base: " + currentProgram.getImageBase());
            if (args.length > 1 && args[1].equals("findmain")) { // diagnostics: just the main detection
                ghidra.program.model.address.AddressIterator eit =
                        currentProgram.getSymbolTable().getExternalEntryPointIterator();
                while (eit.hasNext()) {
                    Address ea = eit.next();
                    Function ef = getFunctionAt(ea);
                    w.println("// entry 0x" + ea + " function " + (ef == null ? "none" : ef.getName()));
                    if (ef == null) continue;
                    DecompileResults r = dec.decompileFunction(ef, 60, monitor);
                    if (r != null && r.decompileCompleted()) w.println(r.getDecompiledFunction().getC());
                    if (r == null || r.getHighFunction() == null) continue;
                    java.util.Iterator<ghidra.program.model.pcode.PcodeOpAST> ops = r.getHighFunction().getPcodeOps();
                    while (ops.hasNext()) {
                        ghidra.program.model.pcode.PcodeOpAST op = ops.next();
                        if (op.getOpcode() != ghidra.program.model.pcode.PcodeOp.CALL) continue;
                        w.println("// first call: " + op);
                        for (int i = 1; i < op.getNumInputs(); i++) {
                            ghidra.program.model.pcode.Varnode v = op.getInput(i);
                            w.println("//   arg" + i + " " + v + " def=" + v.getDef() + " -> " + codeTarget(v, 0));
                        }
                        break;
                    }
                }
                labelMain();
                for (Function f : currentProgram.getFunctionManager().getFunctions(true))
                    if (f.getName().equals("main")) w.println("// main @ 0x" + f.getEntryPoint());
            } else if (args.length > 1) {
                dumpAt(args[1], w);
            } else {
                int made = recoverFunctions();
                if (made > 0) w.println("// recovered " + made + " function(s) Ghidra's analysis missed (named FUN_<addr>)");
                FunctionIterator it = currentProgram.getFunctionManager().getFunctions(true);
                while (it.hasNext() && !monitor.isCancelled()) emit(it.next(), w, null);
            }
        }
        dec.dispose();
    }

    private boolean isCode(Address a) {
        if (a == null || !a.isMemoryAddress()) return false;
        MemoryBlock b = currentProgram.getMemory().getBlock(a);
        return b != null && b.isExecute() && b.isInitialized();
    }

    /** Make a function at a code address if none covers it. Returns the function, or null. */
    private Function ensureFunction(Address a) {
        Function f = getFunctionContaining(a);
        if (f != null) return f;
        if (getInstructionAt(a) == null) {
            if (getDataAt(a) != null && getDataAt(a).isDefined()) return null;
            disassemble(a);
        }
        if (getInstructionAt(a) == null) return null;
        try {
            return createFunction(a, null);
        } catch (Exception e) {
            return null;
        }
    }

    private Address pointerAt(Address a) {
        try {
            long v = currentProgram.getDefaultPointerSize() == 8
                    ? currentProgram.getMemory().getLong(a) : (currentProgram.getMemory().getInt(a) & 0xffffffffL);
            return toAddr(v & ~1L); // clear the ARM Thumb bit
        } catch (Exception e) {
            return null;
        }
    }

    private int recoverFunctions() {
        Listing listing = currentProgram.getListing();
        Set<Address> cand = new LinkedHashSet<>();
        InstructionIterator ii = listing.getInstructions(true);
        while (ii.hasNext() && !monitor.isCancelled()) {
            Instruction ins = ii.next();
            for (Reference ref : ins.getReferencesFrom()) {
                Address to = ref.getToAddress();
                if (!to.isMemoryAddress()) continue;
                if (isCode(to) && getInstructionAt(to) == null && !ref.getReferenceType().isFlow()) {
                    Address p = pointerAt(to); // literal pool entry -> pointer to code
                    if (p != null && isCode(p) && getFunctionContaining(p) == null) cand.add(p);
                }
                if (isCode(to) && getFunctionContaining(to) == null && !ref.getReferenceType().isFlow()) cand.add(to);
            }
        }
        for (Data d : listing.getDefinedData(true)) {
            if (!d.isPointer()) continue;
            Object v = d.getValue();
            if (v instanceof Address && isCode((Address) v) && getFunctionContaining((Address) v) == null) cand.add((Address) v);
        }
        int made = 0;
        for (Address a : cand) {
            if (made >= MAX_CREATED || monitor.isCancelled()) break;
            if (getFunctionContaining(a) != null) continue;
            Function f = ensureFunction(a);
            if (f == null) continue;
            if (f.getBody().getNumAddresses() < 8) { // a pointer into data or padding, not a real function
                removeFunction(f);
                continue;
            }
            made++;
        }
        labelMain();
        return made;
    }

    /** glibc's _start passes main as the first argument to __libc_start_main: find the code pointer the
     *  entry function loads into the first-argument register and name that function main. */
    private void labelMain() {
        for (Function f : currentProgram.getFunctionManager().getFunctions(true))
            if (f.getName().equals("main")) return;
        ghidra.program.model.address.AddressIterator it = currentProgram.getSymbolTable().getExternalEntryPointIterator();
        while (it.hasNext()) {
            Function entry = getFunctionAt(it.next());
            if (entry == null) continue;
            // 1) Ask the decompiler: first call in the entry function, resolve its first argument.
            try {
                DecompileResults r = dec.decompileFunction(entry, 60, monitor);
                ghidra.program.model.pcode.HighFunction hf = r == null ? null : r.getHighFunction();
                if (hf != null) {
                    java.util.Iterator<ghidra.program.model.pcode.PcodeOpAST> ops = hf.getPcodeOps();
                    while (ops.hasNext()) {
                        ghidra.program.model.pcode.PcodeOpAST op = ops.next();
                        if (op.getOpcode() != ghidra.program.model.pcode.PcodeOp.CALL) continue;
                        if (op.getNumInputs() < 2) break;
                        Address t = codeTarget(op.getInput(1), 0);
                        if (t != null && nameMain(t)) return;
                        break; // only the first call is __libc_start_main
                    }
                }
            } catch (Exception e) {
                // fall through to the register heuristic
            }
            // 2) Fallback: a code pointer loaded straight into the first-argument register.
            InstructionIterator ii = currentProgram.getListing().getInstructions(entry.getBody(), true);
            while (ii.hasNext()) {
                Instruction ins = ii.next();
                ghidra.program.model.lang.Register r = ins.getRegister(0);
                if (r == null) continue;
                String rn = r.getName().toLowerCase();
                if (!(rn.equals("rdi") || rn.equals("edi") || rn.equals("r0") || rn.equals("a0"))) continue;
                for (Reference ref : ins.getReferencesFrom()) {
                    Address to = ref.getToAddress();
                    if (!to.isMemoryAddress() || ref.getReferenceType().isFlow()) continue;
                    Address target = isCode(to) && getInstructionAt(to) != null ? to : pointerAt(to);
                    if (target == null || !isCode(target)) continue;
                    if (nameMain(target)) return;
                }
            }
        }
    }

    private boolean nameMain(Address target) {
        Function m = ensureFunction(target);
        if (m != null && !m.getEntryPoint().equals(target)) {
            // _start hands this address to __libc_start_main, so it IS a function entry: analysis merged
            // it into the function before it. Split it out and shrink the other one.
            Function outer = m;
            try {
                m = createFunction(target, null);
                ghidra.app.cmd.function.CreateFunctionCmd.fixupFunctionBody(currentProgram, outer, monitor);
            } catch (Exception e) {
                m = null;
            }
        }
        if (m == null || !m.getEntryPoint().equals(target)) return false;
        try {
            m.setName("main", ghidra.program.model.symbol.SourceType.ANALYSIS);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /** Numeric value of a varnode built only from constants (const, copy, cast, add, ptrsub...). */
    private Long constVal(ghidra.program.model.pcode.Varnode v, int depth) {
        if (v == null || depth > 8) return null;
        if (v.isConstant()) return v.getOffset();
        if (v.isAddress()) { // a word read from read-only memory (e.g. an ARM literal pool) is a constant
            MemoryBlock b = currentProgram.getMemory().getBlock(v.getAddress());
            if (b == null || b.isWrite() || !b.isInitialized()) return null;
            try {
                return v.getSize() == 8 ? currentProgram.getMemory().getLong(v.getAddress())
                        : v.getSize() == 4 ? currentProgram.getMemory().getInt(v.getAddress()) & 0xffffffffL : null;
            } catch (Exception e) {
                return null;
            }
        }
        ghidra.program.model.pcode.PcodeOp d = v.getDef();
        if (d == null) return null;
        switch (d.getOpcode()) {
            case ghidra.program.model.pcode.PcodeOp.COPY:
            case ghidra.program.model.pcode.PcodeOp.CAST:
            case ghidra.program.model.pcode.PcodeOp.INT_ZEXT:
            case ghidra.program.model.pcode.PcodeOp.INT_SEXT:
                return constVal(d.getInput(0), depth + 1);
            case ghidra.program.model.pcode.PcodeOp.INT_ADD:
            case ghidra.program.model.pcode.PcodeOp.PTRSUB: {
                Long a = constVal(d.getInput(0), depth + 1), b = constVal(d.getInput(1), depth + 1);
                return a == null || b == null ? null : a + b;
            }
            case ghidra.program.model.pcode.PcodeOp.PTRADD: {
                Long a = constVal(d.getInput(0), depth + 1), b = constVal(d.getInput(1), depth + 1),
                        c = constVal(d.getInput(2), depth + 1);
                return a == null || b == null || c == null ? null : a + b * c;
            }
            default:
                return null;
        }
    }

    /** Resolve a call argument to a code address: a constant pointer, or a pointer read from memory
     *  (GOT / literal pool) at a constant address. */
    private Address codeTarget(ghidra.program.model.pcode.Varnode v, int depth) {
        if (v == null || depth > 8) return null;
        Long c = constVal(v, 0);
        if (c != null) {
            Address a = toAddr(c & ~1L);
            if (isCode(a)) return a;
        }
        if (v.isAddress()) { // direct read of a global, e.g. a GOT slot
            Address p = pointerAt(v.getAddress());
            if (p != null && isCode(p)) return p;
        }
        ghidra.program.model.pcode.PcodeOp d = v.getDef();
        if (d == null) return null;
        switch (d.getOpcode()) {
            case ghidra.program.model.pcode.PcodeOp.COPY:
            case ghidra.program.model.pcode.PcodeOp.CAST:
                return codeTarget(d.getInput(0), depth + 1);
            case ghidra.program.model.pcode.PcodeOp.LOAD: {
                Long la = constVal(d.getInput(1), 0);
                if (la == null) return null;
                Address p = pointerAt(toAddr(la));
                return p != null && isCode(p) ? p : null;
            }
            default:
                return null;
        }
    }

    private void dumpAt(String spec, PrintWriter w) {
        long v = Long.parseUnsignedLong(spec.toLowerCase().replaceFirst("^0x", ""), 16);
        List<Address> tries = new ArrayList<>();
        tries.add(toAddr(v));
        tries.add(currentProgram.getImageBase().add(v)); // r2 / file-relative address on a PIE
        for (Address a : tries) {
            if (!isCode(a)) continue;
            Function f = ensureFunction(a);
            if (f == null) continue;
            String note = f.getEntryPoint().equals(a) ? null
                    : "address 0x" + a + " is inside " + f.getName() + "; showing the whole function";
            emit(f, w, note);
            return;
        }
        w.println("// ==== NOFUNCTION 0x" + spec + " : not executable code in this program (tried 0x"
                + tries.get(0) + " and 0x" + tries.get(1) + ") ====");
    }

    private void emit(Function f, PrintWriter w, String note) {
        boolean thunk = f.isExternal() || f.isThunk();
        w.println("// ==== FUNCTION " + f.getName() + " @ 0x" + f.getEntryPoint()
                + " size=" + f.getBody().getNumAddresses() + (thunk ? " thunk" : "") + " ====");
        if (note != null) w.println("// (" + note + ")");
        if (thunk) return;
        DecompileResults r = dec.decompileFunction(f, 60, monitor);
        String c = "";
        if (r != null && r.decompileCompleted()) {
            c = r.getDecompiledFunction().getC();
            w.println(c);
        } else {
            w.println("// decompile failed: " + (r == null ? "no result" : r.getErrorMessage()));
        }
        try {
            dumpReferencedData(f, w, c);
        } catch (Exception e) {
            w.println("// (could not list referenced data: " + e + ")");
        }
    }

    private void dumpReferencedData(Function f, PrintWriter w, String c) {
        Listing listing = currentProgram.getListing();
        Memory mem = currentProgram.getMemory();
        SymbolTable st = currentProgram.getSymbolTable();
        Set<Address> seen = new LinkedHashSet<>();
        // Globals the decompiled C names (DAT_0004ef54, &DAT_..., PTR_...): these include data reached
        // through PC-relative literal pools, which plain instruction references miss.
        java.util.regex.Matcher m = java.util.regex.Pattern
                .compile("\\b(?:DAT|PTR_DAT|PTR|BYTE|WORD|DWORD|QWORD)_([0-9a-fA-F]{6,16})\\b").matcher(c);
        while (m.find() && seen.size() < MAX_REFS) {
            Address to;
            try {
                to = toAddr(Long.parseUnsignedLong(m.group(1), 16));
            } catch (Exception e) {
                continue;
            }
            MemoryBlock b = mem.getBlock(to);
            // read-only data can share an executable block with code (static binaries): only skip code
            if (b == null || !b.isInitialized() || listing.getInstructionContaining(to) != null) continue;
            Data dat = listing.getDataAt(to);
            if (dat != null && dat.hasStringValue()) continue;
            seen.add(to);
        }
        InstructionIterator ii = listing.getInstructions(f.getBody(), true);
        while (ii.hasNext() && seen.size() < MAX_REFS) {
            Instruction ins = ii.next();
            for (Reference ref : ins.getReferencesFrom()) {
                if (!ref.getReferenceType().isData()) continue;
                Address to = ref.getToAddress();
                if (!to.isMemoryAddress()) continue;
                MemoryBlock b = mem.getBlock(to);
                if (b == null || !b.isInitialized()) continue;
                if (b.isExecute()) {
                    // ARM literal pool: show what the pooled pointer points at, if it is data
                    Address p = pointerAt(to);
                    if (p == null || isCode(p) || mem.getBlock(p) == null || !mem.getBlock(p).isInitialized()) continue;
                    to = p;
                }
                Data dat = listing.getDataAt(to);
                if (dat != null && dat.hasStringValue()) continue; // decompiler already shows strings inline
                seen.add(to);
            }
        }
        if (seen.isEmpty()) return;
        w.println("// ---- global data referenced by " + f.getName() + " (actual bytes from the file) ----");
        for (Address to : seen) {
            Symbol s = st.getPrimarySymbol(to);
            String name = s != null ? s.getName() : "DAT_" + to;
            int len = 32;
            String how = "first 32 bytes, size unknown";
            Data dat = listing.getDataContaining(to);
            boolean auto = s == null || name.startsWith("DAT_") || name.startsWith("PTR_");
            if (dat != null && dat.isDefined() && dat.getLength() > 1 && dat.getAddress().equals(to)
                    && !(auto && dat.getLength() <= 8 && !dat.isPointer())) {
                len = dat.getLength();
                how = dat.getDataType().getName();
            } else {
                // auto-typed small scalars are often arrays read a word at a time: show up to the next symbol
                SymbolIterator si = st.getSymbolIterator(to.add(1), true);
                while (si.hasNext()) {
                    Symbol n = si.next();
                    Address na = n.getAddress();
                    if (!na.isMemoryAddress() || !na.getAddressSpace().equals(to.getAddressSpace())
                            || na.compareTo(to) <= 0) continue;
                    long gap = na.subtract(to);
                    if (gap > 0 && gap <= 4096 && mem.getBlock(na) == mem.getBlock(to)) {
                        len = (int) gap;
                        how = "up to next symbol " + n.getName();
                    }
                    break;
                }
            }
            int shown = Math.max(1, Math.min(len, MAX_BYTES));
            byte[] buf = new byte[shown];
            int got;
            try {
                got = mem.getBytes(to, buf);
            } catch (Exception e) {
                got = 0;
            }
            StringBuilder hex = new StringBuilder(), asc = new StringBuilder();
            for (int i = 0; i < got; i++) {
                int v = buf[i] & 0xff;
                hex.append(String.format("%02x ", v));
                asc.append(v >= 32 && v < 127 ? (char) v : '.');
            }
            w.println("//   " + name + " @ 0x" + to + " (" + len + " bytes; " + how + "): "
                    + hex.toString().trim() + "  |" + asc + "|"
                    + (len > shown ? "  (first " + shown + " shown; use read_symbol for more)" : ""));
        }
    }
}
