// Synthetic backend only; this file does not observe an operating system or a device.
#include "replay_ram.hpp"
#include <cstring>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <type_traits>

namespace {
using namespace fastly_ram;
#define CHECK(x) do { if (!(x)) { std::cerr << "failed: " << #x << " at " << __LINE__ << '\n'; std::exit(1); } } while (false)
enum class Fault { none, nonresident_post, missing_post_flag };
struct ClockAndSurvey { Tick now{100}; unsigned calls{}; Fault fault{Fault::none}; };

class Fixture {
    std::vector<Byte> mem_;
    ClockAndSurvey& sim_;
public:
    Fixture(std::size_t n, ClockAndSurvey& sim) : mem_(n, 0xda), sim_(sim) {}
    bool ready() const noexcept { return !mem_.empty(); }
    std::size_t page_size() const noexcept { return Block; }
    bool put(std::size_t off, const std::vector<Byte>& data) noexcept {
        if (data.empty() || !inside(mem_.size(), off, data.size())) return false;
        std::memcpy(mem_.data()+off, data.data(), data.size());
        return true;
    }
    bool zero_tail(std::size_t off) noexcept {
        if (off>mem_.size()) return false;
        std::fill(mem_.begin()+off, mem_.end(), Byte{0});
        return true;
    }
    template<class Alloc>
    bool copy_to(std::size_t src, std::vector<Byte,Alloc>& dst, std::size_t out, std::size_t n) noexcept {
        if (!n || !inside(mem_.size(),src,n) || !inside(dst.size(),out,n)) return false;
        std::memcpy(dst.data()+out,mem_.data()+src,n);
        return true;
    }
    bool tick(Tick& t) noexcept { t=sim_.now++; return true; }
    bool frequency(Tick& f) noexcept { f=1000; return true; }
    Query query(std::size_t first, std::size_t n, std::array<Byte,Batch>& flags) noexcept {
        const auto pages=(mem_.size()+Block-1)/Block;
        if (first!=0 || n!=pages || n>Batch) return {false,0,1};
        const bool after=++sim_.calls==2;
        for (std::size_t i=0; i<n; ++i) {
            CHECK(i*Block<mem_.size());
            if (after && i+1==n && sim_.fault==Fault::missing_post_flag) continue;
            flags[i]=after && i+1==n && sim_.fault==Fault::nonresident_post ? 0 : 1;
        }
        return {true,n,0};
    }
};

using R=Replay<Fixture>;
static_assert(!std::is_copy_constructible<R>::value && !std::is_move_constructible<R>::value);
constexpr Plan plan{2*Block,2*Block+1,Block,3};
void start(R& r, const std::vector<Byte>& bytes) {
    CHECK(r.append(bytes) && r.seal() && r.before() && r.start());
}
void copy(R& r, const std::vector<Byte>& bytes, bool distinct=true) {
    std::vector<Byte> staging(Block+2,0xee);
    for (const auto src : {std::size_t{0}, distinct ? Block : std::size_t{0}, std::size_t{0}}) {
        CHECK(r.deliver(src,staging,1));
        CHECK(staging.front()==0xee && staging.back()==0xee);
        CHECK(std::equal(staging.begin()+1,staging.end()-1,bytes.begin()+src));
    }
}
} // namespace

int main() {
    std::vector<Byte> bytes(plan.unique);
    for (std::size_t i=0; i<bytes.size(); ++i) bytes[i]=static_cast<Byte>((i%251)+13*(i/Block));
    for (const auto fault : {Fault::none,Fault::nonresident_post,Fault::missing_post_flag}) {
        ClockAndSurvey sim{}; sim.fault=fault;
        R r(plan,sim);
        start(r,bytes);
        copy(r,bytes);
        CHECK(r.stop());
        const bool done=r.after();
        const auto& report=r.report();
        CHECK(done==(fault==Fault::none));
        CHECK(report.copies==3 && report.distinct_blocks==2 && report.copied_B==3*Block);
        CHECK(report.pre.complete && report.pre.valid_reserved_span_B==plan.reserved && sim.calls==2);
        CHECK(report.observed_at_both_surveys_only==done);
        if (done) CHECK(r.state()==State::finished && report.post.valid_reserved_span_B==plan.reserved);
        if (fault==Fault::nonresident_post) {
            CHECK(r.state()==State::hold && report.failure==Failure::not_resident);
            CHECK(report.post.complete && report.post.valid_reserved_span_B==plan.unique);
        }
        if (fault==Fault::missing_post_flag)
            CHECK(r.state()==State::hold && report.failure==Failure::invalid_flag && !report.post.complete);
    }
    {
        ClockAndSurvey sim; R r(plan,sim);
        start(r,bytes);
        std::vector<Byte> staging(Block,0xee);
        CHECK(!r.deliver(0,staging,std::numeric_limits<std::size_t>::max()));
        CHECK(r.state()==State::hold && r.report().failure==Failure::range && r.report().copied_B==0);
        CHECK(std::all_of(staging.begin(),staging.end(),[](Byte v){return v==0xee;}));
    }
    {
        ClockAndSurvey sim; R r(plan,sim);
        start(r,bytes);
        copy(r,bytes,false);
        CHECK(!r.stop() && r.report().failure==Failure::coverage && r.report().copied_B==3*Block);
        CHECK(r.report().distinct_blocks==1 && !r.report().observed_at_both_surveys_only);
    }
    std::cout << "5 synthetic RAM-copy smoke cases passed; residency and device IO not measured\n";
}
