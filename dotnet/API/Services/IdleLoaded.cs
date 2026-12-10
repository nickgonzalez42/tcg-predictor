using System.Runtime;

namespace API.Services;

// Something large that is loaded the first time it is asked for and let go
// once nobody has asked for it in a while (2026-12-10).
//
// Written for the card scanner: its index and encoder were loaded when the
// API started, about 350 MB that sat in memory day and night on a 1.9 GB
// server for a feature used a few times a week, with a second 244 MB copy
// alive for a moment during the load. The nightly page builder beside it
// was killed for memory on four nights that week.
//
// The value is not disposed when it is let go: a request may still be using
// it. Dropping the reference is enough, a full collection follows, and the
// native parts go with their finalizers.
public sealed class IdleLoaded<T> : IDisposable where T : class
{
    private readonly Func<T> _load;
    private readonly long _idleMs;
    private readonly long _retryMs;
    private readonly Func<long> _now;
    private readonly string _name;
    private readonly Lock _gate = new();
    private readonly Timer? _timer;
    private T? _value;
    private long _lastUsed;
    private long? _failedAt;

    // now: a millisecond clock, replaceable in tests. watch: check for
    // idleness once a minute (tests call ReleaseIfIdle themselves).
    public IdleLoaded(string name, Func<T> load, TimeSpan idle, TimeSpan? retryAfterFailure = null,
        Func<long>? now = null, bool watch = true)
    {
        _name = name;
        _load = load;
        _idleMs = (long)idle.TotalMilliseconds;
        _retryMs = (long)(retryAfterFailure ?? TimeSpan.FromMinutes(5)).TotalMilliseconds;
        _now = now ?? (() => Environment.TickCount64);
        if (watch)
            _timer = new Timer(_ =>
            {
                if (!ReleaseIfIdle()) return;
                var (before, after) = Reclaim();
                Console.WriteLine($"{_name}: the collector's committed memory went from {before} to {after} MB");
            }, null, TimeSpan.FromMinutes(1), TimeSpan.FromMinutes(1));
    }

    public bool IsLoaded { get { lock (_gate) return _value != null; } }

    // The value, loaded now if it is not in memory. Null when it cannot be
    // loaded: a broken or half-copied file must not take a request down
    // with an exception, and it is tried again after a few minutes (the
    // nightly replaces the scanner's files while the API runs).
    public T? Get()
    {
        lock (_gate)
        {
            var now = _now();
            _lastUsed = now;
            if (_value != null) return _value;
            if (_failedAt is { } at && now - at < _retryMs) return null;
            try
            {
                var started = Environment.TickCount64;
                _value = _load();
                _failedAt = null;
                Console.WriteLine($"{_name}: loaded in {Environment.TickCount64 - started} ms");
            }
            catch (Exception e)
            {
                _failedAt = now;
                Console.Error.WriteLine($"{_name} unavailable: {e.GetType().Name}: {e.Message}");
            }
            return _value;
        }
    }

    // Lets the value go when it has not been asked for in the idle time.
    // True when it was let go.
    public bool ReleaseIfIdle()
    {
        lock (_gate)
        {
            if (_value == null || _now() - _lastUsed < _idleMs) return false;
            _value = null;
            Console.WriteLine($"{_name}: let go after {_idleMs / 60000} idle minutes");
            return true;
        }
    }

    // A quarter gigabyte of large arrays does not go back to the system on
    // its own. Aggressive is the mode that asks the collector to give back
    // everything it can. The first version (Forced) logged "let go" on the
    // server and ten minutes later the process still held a 232 MB region,
    // most of it in swap, though the same code on a Mac returned it at once;
    // so the collector's own count is logged, before and after, in MB.
    private static (long Before, long After) Reclaim()
    {
        var before = GC.GetGCMemoryInfo().TotalCommittedBytes >> 20;
        GCSettings.LargeObjectHeapCompactionMode = GCLargeObjectHeapCompactionMode.CompactOnce;
        GC.Collect(GC.MaxGeneration, GCCollectionMode.Aggressive, blocking: true, compacting: true);
        GC.WaitForPendingFinalizers();
        GC.Collect(GC.MaxGeneration, GCCollectionMode.Aggressive, blocking: true, compacting: true);
        return (before, GC.GetGCMemoryInfo().TotalCommittedBytes >> 20);
    }

    public void Dispose()
    {
        _timer?.Dispose();
        lock (_gate)
        {
            (_value as IDisposable)?.Dispose();
            _value = null;
        }
    }
}
