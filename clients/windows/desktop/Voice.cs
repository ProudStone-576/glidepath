using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Threading;

sealed class SpeechGate {
    readonly Queue<byte[]> lead = new Queue<byte[]>();
    readonly Queue<double> recent = new Queue<double>();  // how loud the last two seconds were
    readonly Action<byte[]> send;
    int frames, quiet;
    public SpeechGate(Action<byte[]> send) { this.send = send; }

    // Each frame is 50 ms of signed 24 kHz mono PCM.
    public double Feed(byte[] data) {
        double energy = 0;
        for (int i = 0; i < data.Length; i += 2) {
            double sample = BitConverter.ToInt16(data, i);
            energy += sample * sample;
        }
        double rms = Math.Sqrt(energy * 2 / data.Length);
        // A fan is louder than any fixed level and never pauses, so a phrase
        // would never end: speech is also louder than the room.
        recent.Enqueue(rms);
        if (recent.Count > 40) recent.Dequeue();
        bool speaking = rms >= 200 && (recent.Count < 40 || rms >= 2 * recent.Min());
        if (frames == 0 && !speaking) {
            lead.Enqueue(data);
            if (lead.Count > 5) lead.Dequeue();
        } else {
            while (lead.Count != 0) send(lead.Dequeue());
            send(data);
            quiet = speaking ? 0 : quiet + 1;
            if (++frames >= 550 || quiet >= 15) {
                send(null);
                frames = quiet = 0;
            }
        }
        return Math.Min(1, rms / 5000);
    }
}

sealed class Microphone : IDisposable {
    [StructLayout(LayoutKind.Sequential, Pack=2)]
    struct Format {
        public ushort encoding, channels;
        public uint rate, bytes;
        public ushort align, bits, extra;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct Header {
        public IntPtr data;
        public uint length, recorded;
        public IntPtr user;
        public uint flags, loops;
        public IntPtr next, reserved;
    }
    [DllImport("winmm.dll")] static extern uint waveInOpen(out IntPtr device, uint id, ref Format format, IntPtr callback, IntPtr instance, uint flags);
    [DllImport("winmm.dll")] static extern uint waveInPrepareHeader(IntPtr device, IntPtr header, int size);
    [DllImport("winmm.dll")] static extern uint waveInAddBuffer(IntPtr device, IntPtr header, int size);
    [DllImport("winmm.dll")] static extern uint waveInStart(IntPtr device);
    [DllImport("winmm.dll")] static extern uint waveInReset(IntPtr device);
    [DllImport("winmm.dll")] static extern uint waveInUnprepareHeader(IntPtr device, IntPtr header, int size);
    [DllImport("winmm.dll")] static extern uint waveInClose(IntPtr device);
    readonly int size = Marshal.SizeOf(typeof(Header));
    readonly Queue<IntPtr> buffers = new Queue<IntPtr>();
    readonly DispatcherTimer poll = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(20) };
    IntPtr device;

    static void Check(uint error) {
        if (error != 0) throw new InvalidOperationException("Windows microphone error " + error);
    }

    public void Start(Action<byte[]> feed, Action<Exception> error) {
        var fmt = new Format { encoding=1, channels=1, rate=24000, bytes=48000, align=2, bits=16 };
        Check(waveInOpen(out device, uint.MaxValue, ref fmt, IntPtr.Zero, IntPtr.Zero, 0));
        for (int i = 0; i < 16; i++) {
            var p = Marshal.AllocHGlobal(size + 2400);
            Marshal.StructureToPtr(new Header { data=IntPtr.Add(p,size), length=2400 }, p, false);
            buffers.Enqueue(p);
            Check(waveInPrepareHeader(device,p,size));
            Check(waveInAddBuffer(device,p,size));
        }
        Check(waveInStart(device));
        poll.Tick += delegate {
            try { Drain(feed); }
            catch (Exception e) { poll.Stop(); error(e); }
        };
        poll.Start();
    }

    void Drain(Action<byte[]> feed) {
        while (buffers.Count > 0) {
            var p = buffers.Peek();
            var h = (Header)Marshal.PtrToStructure(p, typeof(Header));
            if ((h.flags & 1) == 0) return;
            var data = new byte[h.recorded];
            Marshal.Copy(h.data, data, 0, data.Length);
            Check(waveInAddBuffer(device,p,size));
            buffers.Enqueue(buffers.Dequeue());
            if (data.Length > 0) feed(data);
        }
    }

    public void Dispose() {
        poll.Stop();
        if (device == IntPtr.Zero) return;
        Check(waveInReset(device));
        while (buffers.Count > 0) {
            Check(waveInUnprepareHeader(device,buffers.Peek(),size));
            Marshal.FreeHGlobal(buffers.Dequeue());
        }
        Check(waveInClose(device));
        device = IntPtr.Zero;
    }
}
