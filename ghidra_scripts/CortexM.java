// Headless Ghidra pre-script for the raw firmware of an ARM Cortex-M chip. Nothing in such a file says where code is, but it starts with
// the vector table: makes functions of the handlers named there, so that the analysis has somewhere to start.
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;

import java.util.LinkedHashMap;
import java.util.Map;

public class CortexM extends GhidraScript {
    static final String[] NAMES = {"", "Reset", "NMI", "HardFault", "MemManage", "BusFault", "UsageFault", "", "", "", "", "SVCall", "DebugMon", "", "PendSV", "SysTick"};

    @Override
    public void run() throws Exception {
        Address base = currentProgram.getMinAddress();
        long size = currentProgram.getMemory().getSize(), first = size;
        Map<Address, String> found = new LinkedHashMap<>();
        for (int i = 1; i < 256 && 4L * i + 4 <= Math.min(size, first); i++) {    // the table ends where the first handler begins
            long to = (getInt(base.add(4L * i)) & 0xffffffffL) - base.getOffset();
            if ((to & 1) == 0 || to - 1 < 8 || to - 1 >= size) {
                if (i >= NAMES.length && to != -base.getOffset()) break;           // unused ones are 0, and a few of the first have other uses
                if (i == 1) return;
                continue;
            }
            first = Math.min(first, to - 1);
            Address at = base.add(to - 1);
            String name = i >= NAMES.length ? "IRQ" + (i - 16) : NAMES[i].isEmpty() ? "Handler" + i : NAMES[i];
            if (!found.containsKey(at)) found.put(at, name);
            else if (!found.get(at).equals("Reset")) found.put(at, "DefaultHandler");      // what a program doesn't use goes to one and the same
        }
        int n = 0;
        for (Map.Entry<Address, String> e : found.entrySet()) {
            disassemble(e.getKey());
            String name = e.getValue();
            if (name.equals("DefaultHandler") && n++ > 0) name += n;
            if (createFunction(e.getKey(), name) != null) addEntryPoint(e.getKey());
        }
        println("vector table: " + found.size() + " handlers");
    }
}
