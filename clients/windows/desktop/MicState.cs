using System;
using System.Runtime.InteropServices;

// The default microphone's Windows mute switch and input volume (Core Audio).
static class MicState {
    [Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioEndpointVolume {
        int RegisterControlChangeNotify(IntPtr notify);
        int UnregisterControlChangeNotify(IntPtr notify);
        int GetChannelCount(out uint count);
        int SetMasterVolumeLevel(float level, ref Guid context);
        int SetMasterVolumeLevelScalar(float level, ref Guid context);
        int GetMasterVolumeLevel(out float level);
        int GetMasterVolumeLevelScalar(out float level);
        int SetChannelVolumeLevel(uint channel, float level, ref Guid context);
        int SetChannelVolumeLevelScalar(uint channel, float level, ref Guid context);
        int GetChannelVolumeLevel(uint channel, out float level);
        int GetChannelVolumeLevelScalar(uint channel, out float level);
        int SetMute([MarshalAs(UnmanagedType.Bool)] bool mute, ref Guid context);
        int GetMute([MarshalAs(UnmanagedType.Bool)] out bool mute);
    }

    [Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice {
        int Activate(ref Guid iid, int context, IntPtr parameters, [MarshalAs(UnmanagedType.IUnknown)] out object device);
    }

    [Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator {
        int EnumAudioEndpoints(int flow, int state, out IntPtr devices);
        int GetDefaultAudioEndpoint(int flow, int role, out IMMDevice device);
    }

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    class MMDeviceEnumerator { }

    const int Capture = 1, Console = 0, AllContexts = 23;

    static IAudioEndpointVolume Endpoint() {
        var devices = (IMMDeviceEnumerator)new MMDeviceEnumerator();
        IMMDevice device;
        if (devices.GetDefaultAudioEndpoint(Capture, Console, out device) != 0 || device == null) return null;
        Guid iid = typeof(IAudioEndpointVolume).GUID;
        object volume;
        if (device.Activate(ref iid, AllContexts, IntPtr.Zero, out volume) != 0) return null;
        return volume as IAudioEndpointVolume;
    }

    // Null when Windows has no default microphone.
    public static string Problem() {
        try {
            var volume = Endpoint();
            if (volume == null) return "Windows has no default microphone. Plug one in or pick one in Sound settings > Input.";
            bool muted;
            float level;
            volume.GetMute(out muted);
            volume.GetMasterVolumeLevelScalar(out level);
            if (muted) return "Your microphone is muted in Windows. Press the mic mute key, or unmute it in Sound settings > Input, then test again.";
            if (level < 0.15f) return "The microphone's input volume in Windows is " + (int)(level * 100) + "%. Raise it in Sound settings > Input.";
            return null;
        } catch (COMException) {
            return null;
        } catch (InvalidCastException) {
            return null;
        }
    }
}
