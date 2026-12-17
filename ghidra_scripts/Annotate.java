// Headless Ghidra post-script: apply ONE annotation to the analysed program and save it.
//   Annotate.java <out> <action> <target> <value> [<function>]
// actions:
//   rename_function  target=function name/address            value=new name
//   rename_global    target=address or label name             value=new name
//   rename_variable  target=variable/param name in <function> value=new name   (5th arg: function)
//   comment          target=address                           value=text (pre-comment, shows in decompiler)
//   set_signature    target=function name/address             value=C prototype, e.g. "int check(char *key, int n)"
//   set_type         target=address of a global               value=C type, e.g. "char[16]", "uint32_t", "struct_x *"
import ghidra.app.cmd.function.ApplyFunctionSignatureCmd;
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.app.util.cparser.C.CParserUtils;
import ghidra.program.model.address.Address;
import ghidra.program.model.data.DataType;
import ghidra.program.model.data.FunctionDefinitionDataType;
import ghidra.program.model.listing.CodeUnit;
import ghidra.program.model.listing.Function;
import ghidra.program.model.pcode.HighFunction;
import ghidra.program.model.pcode.HighFunctionDBUtil;
import ghidra.program.model.pcode.HighSymbol;
import ghidra.program.model.symbol.SourceType;
import ghidra.program.model.symbol.Symbol;
import ghidra.util.data.DataTypeParser;

import java.io.FileWriter;
import java.io.PrintWriter;
import java.util.Iterator;

public class Annotate extends GhidraScript {
    private PrintWriter w;

    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        w = new PrintWriter(new FileWriter(a[0]));
        try {
            String action = a[1], target = a[2], value = a.length > 3 ? a[3] : "";
            String fn = a.length > 4 ? a[4] : "";
            switch (action) {
                case "rename_function": renameFunction(target, value); break;
                case "rename_global": renameGlobal(target, value); break;
                case "rename_variable": renameVariable(fn, target, value); break;
                case "comment": comment(target, value); break;
                case "set_signature": setSignature(target, value); break;
                case "set_type": setType(target, value); break;
                default: w.println("ERROR unknown action " + action);
            }
        } catch (Exception e) {
            w.println("ERROR " + e.getClass().getSimpleName() + ": " + e.getMessage());
        } finally {
            w.close();
        }
    }

    private Address addr(String s) {
        String h = s.trim().toLowerCase().replaceFirst("^(0x|fun_|sub_|fcn\\.|dat_|lab_)", "");
        if (!h.matches("[0-9a-f]{2,16}")) return null;
        try {
            Address ad = toAddr(Long.parseUnsignedLong(h, 16));
            return currentProgram.getMemory().contains(ad) ? ad : null;
        } catch (Exception e) {
            return null;
        }
    }

    private Function func(String t) {
        Address ad = addr(t);
        if (ad != null) {
            Function f = getFunctionContaining(ad);
            if (f != null) return f;
        }
        for (Function f : getGlobalFunctions(t)) if (!f.isExternal()) return f;
        for (Function f : currentProgram.getFunctionManager().getFunctions(true))
            if (f.getName().equalsIgnoreCase(t)) return f;
        return null;
    }

    private void renameFunction(String t, String name) throws Exception {
        Function f = func(t);
        if (f == null) { w.println("ERROR no function '" + t + "'"); return; }
        String old = f.getName();
        f.setName(name, SourceType.USER_DEFINED);
        w.println("OK renamed function " + old + " @ 0x" + f.getEntryPoint() + " -> " + name);
        w.println("RENAME " + old + " " + name);
    }

    private void renameGlobal(String t, String name) throws Exception {
        Address ad = addr(t);
        Symbol s = null;
        if (ad == null) {
            for (Symbol x : currentProgram.getSymbolTable().getSymbols(t)) { s = x; break; }
            if (s == null) { w.println("ERROR no global '" + t + "'"); return; }
            ad = s.getAddress();
        } else {
            s = getSymbolAt(ad);
        }
        String old = s != null ? s.getName() : "DAT_" + ad;
        if (s != null && !s.isDynamic()) s.setName(name, SourceType.USER_DEFINED);
        else createLabel(ad, name, true, SourceType.USER_DEFINED);
        w.println("OK renamed " + old + " @ 0x" + ad + " -> " + name);
        w.println("RENAME " + old + " " + name);
    }

    private void renameVariable(String fname, String var, String name) throws Exception {
        Function f = func(fname);
        if (f == null) { w.println("ERROR rename_variable needs function=<name or address>; no function '" + fname + "'"); return; }
        DecompInterface dec = new DecompInterface();
        dec.openProgram(currentProgram);
        DecompileResults r = dec.decompileFunction(f, 90, monitor);
        HighFunction hf = r == null ? null : r.getHighFunction();
        if (hf == null) { w.println("ERROR could not decompile " + f.getName()); return; }
        Iterator<HighSymbol> it = hf.getLocalSymbolMap().getSymbols();
        StringBuilder names = new StringBuilder();
        while (it.hasNext()) {
            HighSymbol hs = it.next();
            names.append(hs.getName()).append(' ');
            if (hs.getName().equals(var)) {
                HighFunctionDBUtil.updateDBVariable(hs, name, null, SourceType.USER_DEFINED);
                w.println("OK renamed " + var + " -> " + name + " in " + f.getName());
                dec.dispose();
                return;
            }
        }
        dec.dispose();
        w.println("ERROR no variable '" + var + "' in " + f.getName() + "; its variables: " + names.toString().trim());
    }

    private void comment(String t, String text) {
        Address ad = addr(t);
        if (ad == null) {
            Function f = func(t);
            if (f != null) ad = f.getEntryPoint();
        }
        if (ad == null) { w.println("ERROR comment needs an address or function"); return; }
        Function f = getFunctionAt(ad);
        if (f != null) f.setComment(text);
        else currentProgram.getListing().setComment(ad, CodeUnit.PRE_COMMENT, text);
        w.println("OK comment at 0x" + ad);
    }

    private void setSignature(String t, String proto) throws Exception {
        Function f = func(t);
        if (f == null) { w.println("ERROR no function '" + t + "'"); return; }
        FunctionDefinitionDataType fdt = CParserUtils.parseSignature(null, currentProgram, proto.trim().replaceAll(";$", ""), true);
        if (fdt == null) { w.println("ERROR could not parse prototype '" + proto + "' (use plain C types)"); return; }
        String old = f.getName();
        boolean ok = new ApplyFunctionSignatureCmd(f.getEntryPoint(), fdt, SourceType.USER_DEFINED).applyTo(currentProgram);
        w.println(ok ? "OK signature of 0x" + f.getEntryPoint() + " is now " + f.getSignature().getPrototypeString()
                     : "ERROR applying signature failed");
        if (ok && !old.equals(f.getName())) w.println("RENAME " + old + " " + f.getName());
    }

    private void setType(String t, String type) throws Exception {
        Address ad = addr(t);
        if (ad == null) {
            for (Symbol x : currentProgram.getSymbolTable().getSymbols(t)) { ad = x.getAddress(); break; }
        }
        if (ad == null) { w.println("ERROR set_type needs a global's address or name"); return; }
        DataTypeParser p = new DataTypeParser(currentProgram.getDataTypeManager(), currentProgram.getDataTypeManager(),
                null, DataTypeParser.AllowedDataTypes.ALL);
        DataType dt = p.parse(type.trim());
        clearListing(ad, ad.add(Math.max(1, dt.getLength()) - 1));
        createData(ad, dt);
        w.println("OK 0x" + ad + " is now " + dt.getName() + " (" + dt.getLength() + " bytes)");
    }
}
