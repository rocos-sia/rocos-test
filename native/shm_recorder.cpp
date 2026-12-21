// Independent read-only sampler. ABI v2 read-only clients cannot use signal slots.
#include <rocos_shm/shared_memory_config.hpp>
#include <json.hpp>
#include <chrono>
#include <csignal>
#include <cstring>
#include <fstream>
#include <iostream>
#include <thread>

using namespace std::chrono;
using Json = nlohmann::json;
using Bus = rocos::SharedMemoryConfig;

namespace {
volatile std::sig_atomic_t stop = 0;
void shutdown(int) { stop = 1; }

struct Header {
    uint64_t mono_ns, unix_us, stamp_us, heartbeat_ns, instance_id;
    uint64_t online_mask, op_mask;
    double interval_us;
    uint32_t dt_us, state, connected, flags;
};
static_assert(sizeof(Header) == 80);

Json layout(const Bus& bus) {
    Json rows = Json::array();
    for (int i = 0; i < bus.getSlaveNum(); ++i) {
        const auto slave = bus.getSlave(i);
        for (bool output : {false, true}) {
            const int count = output ? slave.output_var_num : slave.input_var_num;
            for (int j = 0; j < count; ++j) {
                const auto& p = output ? slave.output_vars[j] : slave.input_vars[j];
                rows.push_back({{"slave", slave.id}, {"slot", i}, {"name", p.name},
                                {"offset", p.offset}, {"size", p.size}, {"index", p.index},
                                {"sub_index", p.sub_index}, {"direction", output ? "out" : "in"}});
            }
        }
    }
    return {{"abi", rocos::SHM_ABI_VERSION}, {"input_bytes", bus.pd_input_size_},
            {"output_bytes", bus.pd_output_size_}, {"instance_id", bus.header->instance_id},
            {"slave_count", bus.getSlaveNum()}, {"pdo", rows}};
}

void record(int id, uint64_t stale_us) {
    Bus bus(id);
    if (!bus.connect(true)) throw std::runtime_error(bus.lastError());
    const auto period = microseconds(bus.getDt());
    if (period.count() == 0) throw std::runtime_error("Missing master period");
    const uint64_t instance = bus.header->instance_id;
    std::ofstream meta("shm.json");
    meta << layout(bus).dump(2) << std::endl;
    std::ofstream data("shm.bin", std::ios::binary);
    data.write("ROSHM001", 8);
    std::ofstream events("bus.jsonl");
    std::vector<char> raw(bus.pd_input_size_ + bus.pd_output_size_);
    auto deadline = steady_clock::now();
    uint64_t previous = 0, count = 0;
    bool stale = false;
    while (!stop) {
        if (bus.header->instance_id != instance || !rocos::atomicLoad(bus.header->ready))
            throw std::runtime_error("Master instance changed or stopped");
        Header h{};
        h.unix_us = duration_cast<microseconds>(system_clock::now().time_since_epoch()).count();
        h.stamp_us = bus.getTimestamp();
        h.heartbeat_ns = rocos::atomicLoad(bus.ecatBus->heartbeat_mono_ns);
        h.mono_ns = rocos::monotonicNs();
        h.instance_id = instance;
        h.interval_us = bus.getBusCurrentCycleTime();
        h.dt_us = bus.getDt();
        h.state = bus.getBusCurrentState();
        h.connected = rocos::atomicLoad(bus.ecatBus->connected_slave_num);
        for (int i = 0; i < bus.getSlaveNum(); ++i) {
            const auto& slave = bus.ecatBus->slaves[i];
            if (rocos::atomicLoad(slave.online)) h.online_mask |= uint64_t{1} << i;
            if (rocos::atomicLoad(slave.al_state) == ECAT_STATE_OP) h.op_mask |= uint64_t{1} << i;
        }
        if (bus.pd_input_size_) std::memcpy(raw.data(), bus.pdInputPtr, bus.pd_input_size_);
        if (bus.pd_output_size_)
            std::memcpy(raw.data()+bus.pd_input_size_, bus.pdOutputPtr, bus.pd_output_size_);
        if (h.stamp_us != static_cast<uint64_t>(bus.getTimestamp())) h.flags |= 1;
        if (h.stamp_us == previous) h.flags |= 2;
        previous = h.stamp_us;
        const bool lost = !h.heartbeat_ns || h.mono_ns < h.heartbeat_ns ||
                          h.mono_ns - h.heartbeat_ns > stale_us * 1000;
        if (lost) h.flags |= 4;
        if (lost != stale) {
            events << Json{{"kind", lost ? "heartbeat_timeout" : "heartbeat_resumed"},
                           {"mono_ns", h.mono_ns}, {"unix_us", h.unix_us}}.dump() << std::endl;
            stale = lost;
        }
        data.write(reinterpret_cast<const char*>(&h), sizeof(h));
        data.write(raw.data(), raw.size());
        if (++count % 50 == 0) data.flush();
        if (!meta || !data || !events) throw std::runtime_error("Cannot write SHM trace");
        deadline += period;
        const auto now = steady_clock::now();
        if (deadline < now) deadline += ((now - deadline) / period + 1) * period;
        std::this_thread::sleep_until(deadline);
    }
    data.close();
    if (!data) throw std::runtime_error("SHM trace flush failed");
}
} // namespace

int main(int argc, char** argv) {
    if (argc != 3) {
        std::cerr << "Usage: shm_recorder MASTER_ID STALE_US (in a new data directory)\n";
        return 2;
    }
    std::signal(SIGTERM, shutdown);
    std::signal(SIGINT, shutdown);
    try {
        record(std::stoi(argv[1]), std::stoull(argv[2]));
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
