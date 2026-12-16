// Headless Ghidra post-script: decompile every function into one text file.
// Usage: analyzeHeadless ... -postScript DecompileDump.java <output-file>
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionIterator;

import java.io.FileWriter;
import java.io.PrintWriter;

public class DecompileDump extends GhidraScript {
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
            }
        }
        d.dispose();
    }
}
