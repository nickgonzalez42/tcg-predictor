using API.Services;

namespace API.Tests;

// The holder the card scanner's data sits in: loaded by the first request,
// let go after a quiet spell, loaded again by the next. A clock the test
// moves by hand stands in for time.
public class IdleLoadedTests
{
    private sealed class Big { }

    private long _clock;
    private int _loads;

    private IdleLoaded<Big> Holder(Func<Big>? load = null) =>
        new("test data", load ?? (() => { _loads++; return new Big(); }),
            idle: TimeSpan.FromMinutes(15), retryAfterFailure: TimeSpan.FromMinutes(5),
            now: () => _clock, watch: false);

    private void Minutes(int n) => _clock += n * 60_000L;

    [Fact]
    public void Nothing_is_loaded_until_it_is_asked_for()
    {
        using var holder = Holder();
        Assert.False(holder.IsLoaded);
        Assert.Equal(0, _loads);
    }

    [Fact]
    public void The_first_request_loads_it_and_the_next_ones_get_the_same_one()
    {
        using var holder = Holder();
        var first = holder.Get();
        Assert.NotNull(first);
        Assert.Same(first, holder.Get());
        Assert.Equal(1, _loads);
        Assert.True(holder.IsLoaded);
    }

    [Fact]
    public void It_is_kept_while_it_is_being_used()
    {
        using var holder = Holder();
        holder.Get();
        Minutes(14);
        Assert.False(holder.ReleaseIfIdle());
        holder.Get();                                  // a use starts the wait again
        Minutes(14);
        Assert.False(holder.ReleaseIfIdle());
        Assert.Equal(1, _loads);
    }

    [Fact]
    public void It_is_let_go_after_fifteen_idle_minutes_and_loaded_again_by_the_next_request()
    {
        using var holder = Holder();
        var first = holder.Get();
        Minutes(15);
        Assert.True(holder.ReleaseIfIdle());
        Assert.False(holder.IsLoaded);
        Assert.False(holder.ReleaseIfIdle());          // nothing left to let go
        var second = holder.Get();
        Assert.NotNull(second);
        Assert.NotSame(first, second);
        Assert.Equal(2, _loads);
    }

    [Fact]
    public void A_load_that_fails_answers_nothing_and_is_tried_again_only_after_five_minutes()
    {
        var broken = true;
        using var holder = Holder(() =>
        {
            _loads++;
            return broken ? throw new InvalidDataException("half-copied file") : new Big();
        });
        Assert.Null(holder.Get());
        Assert.Null(holder.Get());                     // not tried on every request
        Assert.Equal(1, _loads);
        broken = false;
        Minutes(4);
        Assert.Null(holder.Get());
        Assert.Equal(1, _loads);
        Minutes(5);
        Assert.NotNull(holder.Get());
        Assert.Equal(2, _loads);
    }
}
