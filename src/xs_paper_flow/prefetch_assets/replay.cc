#include <algorithm>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <type_traits>
#include <vector>
#include "candidate.hh"

using namespace prefetch_agent;
static_assert(std::is_trivially_copyable<candidate::Predictor>::value,
              "Predictor state must be self-contained");
static_assert(sizeof(candidate::Predictor) <= STATE_BUDGET,
              "Candidate exceeds state budget");

struct Entry { uint64_t line = 0, ready = 0; bool valid = false, used = false, cross = false; };
int main(int argc, char **argv)
{
    if (argc != 10) return 2;
    const uint64_t latency = std::stoull(argv[2]);
    const unsigned entries = std::stoul(argv[3]);
    const uint64_t gap = std::stoull(argv[4]);
    const unsigned ports = std::stoul(argv[5]);
    const uint64_t targetPC = std::stoull(argv[6]);
    const bool allowCrossPage = std::stoul(argv[7]);
    const uint64_t translationLatency = std::stoull(argv[8]);
    const unsigned translationEntries = std::stoul(argv[9]);
    if (!entries || !ports || !gap || !translationEntries || !translationLatency) return 2;
    std::ifstream input(argv[1]);
    if (!input) return 2;
    candidate::Predictor engine{};
    std::vector<Entry> cache(entries);
    std::vector<uint64_t> translations(translationEntries, 0);
    uint64_t accesses = 0, misses = 0, issued = 0, useful = 0, late = 0;
    uint64_t unused = 0, duplicates = 0, portDrops = 0, hits = 0;
    uint64_t targetMisses = 0, targetUseful = 0, targetLate = 0;
    uint64_t crossIssued = 0, crossUseful = 0, translationDrops = 0;
    uint64_t cycle = 0, portCycle = 0; unsigned usedPorts = 0;
    uint64_t nextTrain = 0;
    std::string row;
    while (std::getline(input, row)) {
        std::istringstream s(row);
        uint64_t tick, pc, line; unsigned miss, wasLate, merged = 0;
        if (!(s >> tick >> pc >> line >> miss >> wasLate)) return 3;
        s >> merged;
        // A replay contains the original interleaved demand stream.
        cycle = std::max(cycle, tick);
        ++accesses; misses += miss;
        targetMisses += miss && pc == targetPC;
        auto &slot = cache[line % entries];
        if (slot.valid && slot.line == line) {
            if (slot.ready <= cycle) {
                ++hits;
                if (!slot.used) {
                    useful += miss;
                    crossUseful += miss && slot.cross;
                    targetUseful += miss && pc == targetPC;
                    slot.used = true;
                }
            } else if (miss) {
                ++late;
                targetLate += pc == targetPC;
                slot.used = true;
            }
        }
        Prediction out[1]{};
        if (cycle < nextTrain) continue;
        nextTrain = cycle + 1;
        const unsigned n = engine.access(Access{cycle, pc, line, bool(miss),
                                               bool(wasLate)}, out, 1);
        if (n > 1) return 4;
        for (unsigned i = 0; i < n; ++i) {
            if (portCycle != cycle / gap) { portCycle = cycle / gap; usedPorts = 0; }
            if (usedPorts == ports) { ++portDrops; continue; }
            ++usedPorts;
            const auto target = out[i].line;
            const bool cross = (target >> 6) != (line >> 6);
            if (cross && !allowCrossPage) continue;
            auto &dst = cache[target % entries];
            if (target == line || (dst.valid && dst.line == target)) {
                ++duplicates; continue;
            }
            if (cross) {
                auto free = std::min_element(translations.begin(), translations.end());
                if (*free > cycle) { ++translationDrops; continue; }
                *free = cycle + translationLatency;
                ++crossIssued;
            }
            if (dst.valid && !dst.used) ++unused;
            dst = Entry{target, cycle + latency + (cross ? translationLatency : 0), true, false, cross};
            ++issued;
        }
    }
    for (const auto &e : cache) unused += e.valid && !e.used;
    std::cout << "{\"accesses\":" << accesses << ",\"residual_misses\":" << misses
        << ",\"issued\":" << issued << ",\"useful\":" << useful
        << ",\"late\":" << late << ",\"unused\":" << unused
        << ",\"duplicates\":" << duplicates << ",\"port_drops\":" << portDrops
        << ",\"cross_page_issued\":" << crossIssued
        << ",\"cross_page_useful\":" << crossUseful
        << ",\"translation_drops\":" << translationDrops
        << ",\"target_misses\":" << targetMisses
        << ",\"target_useful\":" << targetUseful
        << ",\"target_late\":" << targetLate
        << ",\"state_bytes\":" << sizeof(engine) << "}\n";
}
