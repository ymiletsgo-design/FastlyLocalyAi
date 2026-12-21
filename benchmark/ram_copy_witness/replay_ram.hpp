#pragma once
// An in-process origin witness, NOT a replay verifier or a disk-I/O observer.
#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <optional>
#include <utility>
#include <vector>

namespace fastly_ram {
using Byte = std::uint8_t;
using U64 = std::uint64_t;
using Tick = std::int64_t;
constexpr std::size_t Block = 4096;
constexpr std::size_t Cap = 256u * 1024u * 1024u;
constexpr std::size_t Batch = 256;
constexpr std::size_t MaxReads = 131072;
struct Plan { std::size_t unique, reserved, width, reads; };
inline bool good(Plan p) noexcept {
    return (p.width == Block || p.width == 2 * Block) && p.unique >= p.width &&
           p.reserved >= p.unique && p.reserved <= Cap && p.unique % p.width == 0 &&
           p.reads >= p.unique / p.width && p.reads <= MaxReads;
}
// Subtraction form is safe even for hostile SIZE_MAX offsets.
inline bool inside(std::size_t total, std::size_t off, std::size_t len) noexcept {
    return off <= total && len <= total - off;
}
enum class Failure { none, plan, allocation, geometry, order, load, clock, query,
                     short_query, invalid_flag, not_resident, range, copy, coverage };
struct Query { bool ok; std::size_t returned; std::uint32_t error; };
// valid_reserved_span_B counts reserved logical bytes, excludes unused tail of a system page.
struct Sample {
    std::optional<Tick> first, last;
    std::size_t expected_pages{}, observed_pages{}, valid_pages{}, valid_reserved_span_B{};
    bool complete{};
    std::optional<std::uint32_t> os_error;
};
struct Report {
    Plan plan; // Requested; not itself evidence of allocation or delivery.
    Failure failure{Failure::none};
    std::size_t system_page_B{}, observed_reservation_B{}, loaded_B{};
    std::size_t copies{}, distinct_blocks{};
    U64 copied_B{};
    std::optional<Tick> ticks_per_second, start, stop;
    Sample pre, post;
    bool observed_at_both_surveys_only{};
};
enum class State { loading, sealed, pre_done, serving, stopped, finished, hold };

// Single writer / one request. Never reuse, copy or move the object. No backend or
// owned buffer address escapes. Staging is a pre-sized caller-owned vector.
template<class Backend>
class Replay final {
    Backend b_;
    State state_{State::loading};
    Report r_;
    std::size_t page_{};
    std::optional<Tick> prev_;
    std::array<Byte, Cap / Block / 8> visited_{};
    bool fail(Failure f) noexcept {
        if (r_.failure == Failure::none) r_.failure=f;
        r_.observed_at_both_surveys_only=false; state_=State::hold; return false;
    }
    bool need(State s) noexcept { return state_==s || fail(Failure::order); }
    bool clock(std::optional<Tick>& out) noexcept {
        Tick t{};
        if (!b_.tick(t) || t<0 || (prev_ && t<*prev_)) return fail(Failure::clock);
        prev_=t; out=t; return true;
    }
    bool sample(Sample& s) noexcept {
        Tick f{};
        if (!b_.frequency(f) || f<=0 || (r_.ticks_per_second && f!=*r_.ticks_per_second))
            return fail(Failure::clock);
        r_.ticks_per_second=f;
        if (!clock(s.first)) return false;
        const auto cap=r_.plan.reserved;
        s.expected_pages=1+(cap-1)/page_;
        std::array<Byte,Batch> flags{};
        Failure problem=Failure::none;
        for (std::size_t begin=0; begin<s.expected_pages;) {
            const auto n=std::min(Batch,s.expected_pages-begin);
            flags.fill(0xff); // Fail closed on a backend omitting an entry.
            const Query q=b_.query(begin,n,flags);
            if (!q.ok) { s.os_error=q.error; problem=Failure::query; break; }
            if (q.returned!=n) { problem=Failure::short_query; break; }
            for (std::size_t j=0;j<n;++j) {
                if (flags[j]>1) { problem=Failure::invalid_flag; break; }
                const auto offset=(begin+j)*page_; // begin+j <= (cap-1)/page_.
                ++s.observed_pages;
                if (flags[j]==1) {
                    ++s.valid_pages; s.valid_reserved_span_B+=std::min(page_,cap-offset);
                }
            }
            if (problem!=Failure::none) break;
            begin+=n;
        }
        if (!clock(s.last)) return false;
        if (problem!=Failure::none) return fail(problem);
        s.complete=(s.observed_pages==s.expected_pages);
        if (!s.complete || s.valid_pages!=s.expected_pages || s.valid_reserved_span_B!=cap)
            return fail(Failure::not_resident);
        return true;
    }
public:
    template<class... Args> explicit Replay(Plan p, Args&&... args)
        : b_(good(p)?p.reserved:0, std::forward<Args>(args)...), r_{} {
        r_.plan=p;
        if (!good(p)) { fail(Failure::plan); return; }
        if (!b_.ready()) { fail(Failure::allocation); return; }
        page_=b_.page_size(); // basic pages, no huge pages or foreign allocations
        if (page_<Block || page_>65536 || (page_&(page_-1))!=0) {
            fail(Failure::geometry); return;
        }
        r_.system_page_B=page_; r_.observed_reservation_B=p.reserved;
    }
    Replay(const Replay&)=delete; Replay& operator=(const Replay&)=delete;
    Replay(Replay&&)=delete; Replay& operator=(Replay&&)=delete;
    const Report& report() const noexcept { return r_; }
    State state() const noexcept { return state_; }
    bool append(const std::vector<Byte>& chunk) noexcept {
        if (!need(State::loading)) return false;
        if (chunk.empty() || !inside(r_.plan.unique,r_.loaded_B,chunk.size()) ||
            !b_.put(r_.loaded_B,chunk)) return fail(Failure::load);
        r_.loaded_B+=chunk.size(); return true;
    }
    bool seal() noexcept {
        if (!need(State::loading)) return false;
        if (r_.loaded_B!=r_.plan.unique || !b_.zero_tail(r_.loaded_B)) return fail(Failure::load);
        state_=State::sealed; return true;
    }
    bool before() noexcept {
        if (!need(State::sealed) || !sample(r_.pre)) return false;
        state_=State::pre_done; return true;
    }
    bool start() noexcept {
        if (!need(State::pre_done) || !clock(r_.start)) return false;
        state_=State::serving; return true;
    }
    template<class Alloc> bool deliver(std::size_t src, std::vector<Byte,Alloc>& staging, std::size_t dst) noexcept {
        if (!need(State::serving)) return false;
        const auto w=r_.plan.width;
        if (r_.copies>=r_.plan.reads || src%w || !inside(r_.plan.unique,src,w) ||
            !inside(staging.size(),dst,w)) return fail(Failure::range);
        if (!b_.copy_to(src,staging,dst,w)) return fail(Failure::copy);
        // The provider performed the copy into the caller's staging before we count it.
        ++r_.copies; r_.copied_B+=w; // at most MaxReads * 8192
        const auto id=src/w;
        const auto mask=static_cast<Byte>(1u<<(id%8));
        if ((visited_[id/8]&mask)==0) { visited_[id/8]|=mask; ++r_.distinct_blocks; }
        return true;
    }
    bool stop() noexcept {
        if (!need(State::serving) || !clock(r_.stop)) return false;
        if (*r_.stop<=*r_.start) return fail(Failure::clock);
        if (r_.copies!=r_.plan.reads || r_.distinct_blocks!=r_.plan.unique/r_.plan.width)
            return fail(Failure::coverage);
        state_=State::stopped; return true;
    }
    bool after() noexcept {
        if (!need(State::stopped) || !sample(r_.post)) return false;
        state_=State::finished; r_.observed_at_both_surveys_only=true; return true;
    }
};
} // namespace fastly_ram
