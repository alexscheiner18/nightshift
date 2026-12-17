// Headless Ghidra post-script for structured cross-references, run on the analysed project.
//   Xrefs.java <out> refs <target>                 who calls / uses target, what it calls / uses
//   Xrefs.java <out> callees <target> <depth>      call tree below a function
//   Xrefs.java <out> callers <target> <depth>      call tree above a function (who reaches it)
// target: function name, address (0x...), global/label name, or text of a string ("str:...").
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Data;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.listing.InstructionIterator;
import ghidra.program.model.symbol.Reference;
import ghidra.program.model.symbol.ReferenceIterator;
import ghidra.program.model.symbol.Symbol;

import java.io.FileWriter;
import java.io.PrintWriter;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

public class Xrefs extends GhidraScript {
    static final int MAX_LIST = 60;
    static final int MAX_EDGES = 160;
    private PrintWriter w;

    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        w = new PrintWriter(new FileWriter(a[0]));
        try {
            String mode = a[1], target = a[2];
            int depth = a.length > 3 ? Math.max(1, Math.min(5, Integer.parseInt(a[3]))) : 2;
            List<Address> where = resolve(target);
            if (where.isEmpty()) {
                w.println("NOTFOUND no function, symbol, address or string matches '" + target + "'");
                return;
            }
            if (mode.equals("refs")) {
                int n = 0;
                for (Address t : where) {
                    if (n++ >= 5) { w.println("[" + (where.size() - 5) + " more matches not shown; be more specific]"); break; }
                    refs(t);
                    w.println();
                }
            } else {
                Function f = getFunctionContaining(where.get(0));
                if (f == null) { w.println("NOTFOUND '" + target + "' is not inside a function"); return; }
                w.println((mode.equals("callers") ? "Callers of " : "Calls made by ") + label(f) + " (depth " + depth + "):");
                int[] edges = {0};
                tree(f, mode.equals("callers"), depth, 1, new HashSet<>(), edges);
                if (edges[0] >= MAX_EDGES) w.println("[tree cut at " + MAX_EDGES + " edges; start lower or use less depth]");
            }
        } finally {
            w.close();
        }
    }

    // ---------------------------------------------------------------- target resolution
    private List<Address> resolve(String t) {
        List<Address> out = new ArrayList<>();
        String s = t.trim();
        if (s.startsWith("str:")) return strings(s.substring(4));
        String hex = s.toLowerCase().replaceFirst("^(0x|fun_|sub_|fcn\\.|dat_|lab_)", "");
        if (hex.matches("[0-9a-f]{3,16}")) {
            try {
                Address ad = toAddr(Long.parseUnsignedLong(hex, 16));
                if (currentProgram.getMemory().contains(ad)) { out.add(ad); return out; }
            } catch (Exception e) { /* not an address */ }
        }
        for (Function f : getGlobalFunctions(s)) out.add(f.getEntryPoint());
        if (out.isEmpty())
            for (Symbol sym : currentProgram.getSymbolTable().getSymbols(s)) out.add(sym.getAddress());
        if (out.isEmpty()) { // case-insensitive / substring on function names
            String low = s.toLowerCase();
            for (Function f : currentProgram.getFunctionManager().getFunctions(true)) {
                String n = f.getName().toLowerCase();
                if (n.equals(low)) { out.clear(); out.add(f.getEntryPoint()); break; }
                if (n.contains(low) && out.size() < 20) out.add(f.getEntryPoint());
            }
        }
        if (out.isEmpty() && s.length() >= 4) out = strings(s);
        return out;
    }

    private List<Address> strings(String text) {
        List<Address> out = new ArrayList<>();
        String low = text.toLowerCase();
        for (Data d : currentProgram.getListing().getDefinedData(true)) {
            if (!d.hasStringValue()) continue;
            Object v = d.getValue();
            if (v != null && v.toString().toLowerCase().contains(low)) {
                out.add(d.getAddress());
                if (out.size() >= 10) break;
            }
        }
        return out;
    }

    // ---------------------------------------------------------------- formatting
    private String label(Function f) {
        return f.getName() + " @ 0x" + f.getEntryPoint() + (f.isThunk() ? " (thunk)" : "") + (f.isExternal() ? " (import)" : "");
    }

    private String describe(Address a) {
        Function f = getFunctionAt(a);
        if (f != null) return "function " + label(f);
        Data d = getDataAt(a);
        Symbol s = getSymbolAt(a);
        String name = s != null ? s.getName() : "0x" + a;
        if (d != null && d.hasStringValue()) return "string " + name + " @ 0x" + a + " = " + clip(String.valueOf(d.getValue()), 120);
        if (d != null) return "data " + name + " @ 0x" + a + " (" + d.getDataType().getName() + ", " + d.getLength() + " bytes)";
        Function in = getFunctionContaining(a);
        if (in != null) return "code 0x" + a + " inside " + label(in);
        return name + " @ 0x" + a;
    }

    private String clip(String s, int n) {
        s = s.replace("\n", "\\n").replace("\r", "\\r");
        return s.length() > n ? s.substring(0, n) + "…" : "\"" + s + "\"";
    }

    private String fromLabel(Address from) {
        Function f = getFunctionContaining(from);
        return f == null ? "0x" + from + " (no function)" : f.getName() + " @ 0x" + f.getEntryPoint() + "  (at 0x" + from + ")";
    }

    // ---------------------------------------------------------------- refs
    private void refs(Address t) {
        w.println("TARGET " + describe(t));
        Map<String, List<String>> to = new LinkedHashMap<>();
        ReferenceIterator it = currentProgram.getReferenceManager().getReferencesTo(t);
        int n = 0;
        ghidra.program.model.address.AddressSetView loaded = currentProgram.getMemory().getLoadedAndInitializedAddressSet();
        while (it.hasNext()) {
            Reference r = it.next();
            if (!loaded.contains(r.getFromAddress())) continue; // file headers / section tables
            String kind = r.getReferenceType().isCall() ? "called from"
                    : r.getReferenceType().isFlow() ? "jumped to from"
                    : r.getReferenceType().isWrite() ? "written by"
                    : r.getReferenceType().isRead() ? "read by" : "address taken by";
            to.computeIfAbsent(kind, k -> new ArrayList<>()).add(fromLabel(r.getFromAddress()));
            n++;
        }
        // thunks / imports: also report callers of functions that thunk to this one
        Function tf = getFunctionAt(t);
        if (tf != null) {
            Address[] thunks = tf.getFunctionThunkAddresses(true);
            if (thunks != null) for (Address th : thunks) {
                ReferenceIterator ti = currentProgram.getReferenceManager().getReferencesTo(th);
                while (ti.hasNext()) {
                    Reference r = ti.next();
                    if (r.getReferenceType().isCall()) {
                        to.computeIfAbsent("called (via thunk) from", k -> new ArrayList<>()).add(fromLabel(r.getFromAddress()));
                        n++;
                    }
                }
            }
        }
        if (n == 0) w.println("  no references to it (it may be reached only through a computed pointer)");
        for (Map.Entry<String, List<String>> e : to.entrySet()) {
            List<String> v = e.getValue();
            w.println("  " + e.getKey() + " (" + v.size() + "):");
            for (int i = 0; i < Math.min(v.size(), MAX_LIST); i++) w.println("    " + v.get(i));
            if (v.size() > MAX_LIST) w.println("    [+" + (v.size() - MAX_LIST) + " more]");
        }
        if (tf == null || tf.isExternal()) return;
        // what the function itself calls and uses
        Map<String, String> calls = new TreeMap<>();
        Map<String, String> uses = new TreeMap<>();
        InstructionIterator ii = currentProgram.getListing().getInstructions(tf.getBody(), true);
        while (ii.hasNext()) {
            Instruction ins = ii.next();
            for (Reference r : ins.getReferencesFrom()) {
                Address d = r.getToAddress();
                if (!d.isMemoryAddress() && !d.isExternalAddress()) continue;
                if (r.getReferenceType().isCall()) {
                    Function c = getFunctionAt(d);
                    if (c != null && c.isThunk() && c.getThunkedFunction(true) != null) c = c.getThunkedFunction(true);
                    String k = c != null ? c.getName() : "0x" + d;
                    calls.merge(k, "0x" + ins.getAddress(), (x, y) -> x.split(",").length < 4 ? x + "," + y : x);
                } else if (!r.getReferenceType().isFlow()) {
                    if (tf.getBody().contains(d)) continue;
                    uses.putIfAbsent(describe(d), r.getReferenceType().isWrite() ? "write" : "read");
                }
            }
        }
        w.println("  calls (" + calls.size() + "), callee  [call sites]:");
        int i = 0;
        for (Map.Entry<String, String> e : calls.entrySet()) {
            if (i++ >= MAX_LIST) { w.println("    [+" + (calls.size() - MAX_LIST) + " more]"); break; }
            Function c = null;
            for (Function g : getGlobalFunctions(e.getKey())) { c = g; break; }
            w.println("    " + e.getKey() + (c != null && !c.isExternal() ? " @ 0x" + c.getEntryPoint() : c != null ? " (import)" : "")
                    + "  [" + e.getValue() + "]");
        }
        w.println("  uses data (" + uses.size() + "):");
        i = 0;
        for (Map.Entry<String, String> e : uses.entrySet()) {
            if (i++ >= MAX_LIST) { w.println("    [+" + (uses.size() - MAX_LIST) + " more]"); break; }
            w.println("    " + e.getValue() + "  " + e.getKey());
        }
    }

    // ---------------------------------------------------------------- call trees
    private void tree(Function f, boolean up, int depth, int lvl, Set<Function> seen, int[] edges) {
        if (lvl > depth || edges[0] >= MAX_EDGES) return;
        seen.add(f);
        Set<Function> next = new HashSet<>(up ? f.getCallingFunctions(monitor) : f.getCalledFunctions(monitor));
        if (up) { // an import is called through its PLT thunks
            Address[] th = f.getFunctionThunkAddresses(true);
            if (th != null) for (Address t : th) {
                Function tf = getFunctionAt(t);
                if (tf != null) { next.remove(tf); next.addAll(tf.getCallingFunctions(monitor)); }
            }
        }
        List<Function> sorted = new ArrayList<>(next);
        sorted.sort((x, y) -> x.getEntryPoint().compareTo(y.getEntryPoint()));
        String pad = "  ".repeat(lvl);
        for (Function c : sorted) {
            if (edges[0]++ >= MAX_EDGES) return;
            Function real = c.isThunk() && c.getThunkedFunction(true) != null ? c.getThunkedFunction(true) : c;
            boolean leaf = real.isExternal();
            boolean again = seen.contains(c);
            w.println(pad + (up ? "<- " : "-> ") + real.getName() + (leaf ? " (import)" : " @ 0x" + c.getEntryPoint())
                    + (again && !leaf ? " (already shown)" : ""));
            if (!again && !leaf) tree(c, up, depth, lvl + 1, seen, edges);
        }
    }
}
