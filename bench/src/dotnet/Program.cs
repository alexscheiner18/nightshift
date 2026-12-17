using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;

namespace Kestrel.Licensing
{
    internal static class Program
    {
        private static int Main(string[] args)
        {
            Console.WriteLine("Kestrel Analyzer Suite - license activation");
            if (args.Length != 1)
            {
                Console.WriteLine("usage: KestrelLicense <license-key>");
                return 2;
            }
            string k = args[0].Trim().ToUpperInvariant();
            if (k == "TRIAL-0000-0000-0000")
            {
                Console.WriteLine("Trial key: 14 days, Basic edition.");
                return 0;
            }
            if (Q.V(k))
            {
                Console.WriteLine("Activated: Enterprise edition.");
                return 0;
            }
            Console.WriteLine("Invalid license key.");
            return 1;
        }
    }

    internal static class Q
    {
        // the expected (transformed) key lives AES-encrypted in an embedded resource
        private static byte[] T()
        {
            string seed = "kestrel/" + typeof(Q).Assembly.GetName().Version;
            if (Debugger.IsAttached) seed += "/dbg";
            byte[] h = SHA256.HashData(Encoding.UTF8.GetBytes(seed));
            byte[] key = new byte[16], iv = new byte[16];
            Array.Copy(h, 0, key, 0, 16);
            Array.Copy(h, 16, iv, 0, 16);
            using Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("Kestrel.Licensing.r0");
            using MemoryStream m = new MemoryStream();
            s.CopyTo(m);
            using Aes a = Aes.Create();
            a.Key = key;
            try { return a.DecryptCbc(m.ToArray(), iv); }
            catch (CryptographicException) { return new byte[0]; }
        }

        internal static bool V(string k)
        {
            if (k.Length != 19) return false;
            for (int i = 4; i < 19; i += 5) if (k[i] != '-') return false;
            byte[] t = T();
            if (t.Length != k.Length) return false;
            byte acc = 0x5A;
            int bad = 0;
            for (int i = 0; i < k.Length; i++)
            {
                byte v = (byte)(((byte)k[i] * 7 + i * 13) ^ acc);
                acc = (byte)(acc + v);
                bad |= v ^ t[i];
            }
            return bad == 0;
        }
    }
}
