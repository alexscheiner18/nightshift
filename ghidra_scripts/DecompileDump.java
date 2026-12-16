// Headless Ghidra post-script: decompile every function into one text file.
// After each function it lists the global data the function references, with the actual
// bytes, so the model never has to go hunting for "where is secret[] and what's in it".
// Usage: analyzeHeadless ... -postScript DecompileDump.java <output-file>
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
import java.util.LinkedHashSet;
import java.util.Set;

public class DecompileDump extends GhidraScript {
    static final int MAX_REFS = 24;
    static final int MAX_BYTES = 64;

    @Override
    public void run() throws Exception {
        String out = getScriptArgs()[0];
        DecompInterface d = new DecompInterface();
        d.openProgram(currentProgram);
        try (PrintWriter w = new PrintWriter(new FileWriter(out))) {
            w.println("// program: " + currentProgram.getName() + " language: "
                    + currentProgram.getLanguageID() + " base: " + currentProgram.getImageBase());
            FunctionIterator it = currentProgram.getFunctionManager().getFunctions(true);
            while (it.hasNext() && !monitor.isCancelled()) {
                Function f = it.next();
                boolean thunk = f.isExternal() || f.isThunk();
                w.println("// ==== FUNCTION " + f.getName() + " @ 0x" + f.getEntryPoint()
                        + " size=" + f.getBody().getNumAddresses() + (thunk ? " thunk" : "") + " ====");
                if (thunk) continue;
                DecompileResults r = d.decompileFunction(f, 30, monitor);
                if (r != null && r.decompileCompleted()) {
                    w.println(r.getDecompiledFunction().getC());
                } else {
                    w.println("// decompile failed: " + (r == null ? "no result" : r.getErrorMessage()));
                }
                try {
                    dumpReferencedData(f, w);
                } catch (Exception e) {
                    w.println("// (could not list referenced data: " + e + ")");
                }
            }
        }
        d.dispose();
    }

    private void dumpReferencedData(Function f, PrintWriter w) {
        Listing listing = currentProgram.getListing();
        Memory mem = currentProgram.getMemory();
        SymbolTable st = currentProgram.getSymbolTable();
        Set<Address> seen = new LinkedHashSet<>();
        InstructionIterator ii = listing.getInstructions(f.getBody(), true);
        while (ii.hasNext() && seen.size() < MAX_REFS) {
            Instruction ins = ii.next();
            for (Reference ref : ins.getReferencesFrom()) {
                if (!ref.getReferenceType().isData()) continue;
                Address to = ref.getToAddress();
                if (!to.isMemoryAddress()) continue;
                MemoryBlock b = mem.getBlock(to);
                if (b == null || !b.isInitialized() || b.isExecute()) continue;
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
            if (dat != null && dat.isDefined() && dat.getLength() > 1 && dat.getAddress().equals(to)) {
                len = dat.getLength();
                how = dat.getDataType().getName();
            } else {
                SymbolIterator si = st.getSymbolIterator(to.add(1), true);
                while (si.hasNext()) {
                    Symbol n = si.next();
                    Address na = n.getAddress();
                    if (!na.isMemoryAddress() || na.compareTo(to) <= 0) continue;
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
