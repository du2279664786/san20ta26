// New local searches using the pinned Hansen/Wang tape, evaluator and allocator.
// Ideas: KuantumKnight/Santa2026 closure-pair and recipes. No upstream code loaded at run time.
#include "common.inc"
    Tape improve(const std::vector<Tape>& tapes) {
        Tape best = tapes.front();
        Graph g = graph_from(best);
        std::vector<Value> live;
        if (!order_for(g, targets, live) || live.size() > 600) return best;
        g = live_only(g, live);
        std::vector<Value> pool = starts;
        pool.insert(pool.end(), live.begin(), live.end());
        std::shuffle(live.begin(), live.end(), rng);
        std::shuffle(pool.begin(), pool.end(), rng);
        int budget = rounds;
        auto accept = [&]() {
            --budget;
            std::vector<Value> order;
            Tape result;
            if (order_for(g, targets, order) && order.size() < best.size() &&
                compile(g, result) && result.size() < best.size()) {
                best = std::move(result);
                return true;
            }
            return false;
        };
#ifdef CLOSURE_PAIR
        // Both outgoing branches have to be rerouted to release a shared node.
        std::unordered_map<Value, std::set<Value>> users;
        std::unordered_set<Value> fixed(targets.begin(), targets.end());
        for (Value d : live) {
            auto r = g.at(d);
            users[r.a].insert(d);
            users[r.b].insert(d);
        }
        auto replacements = [&](Value d, Value cut) {
            std::vector<Recipe> out;
            for (Value x : pool) for (auto r : inverses(d, x)) {
                if (r.a == cut || r.b == cut || r.a == d || r.b == d) continue;
                if (g.count(r.a) && g.count(r.b)) out.push_back(r);
            }
            return out;
        };
        for (Value cut : live) {
            if (fixed.count(cut) || users[cut].size() < 2) continue;
            std::vector<Value> deps(users[cut].begin(), users[cut].end());
            std::shuffle(deps.begin(), deps.end(), rng);
            // Two users keep the original pair. A wider node tries a few pairs
            // instead of being skipped, and the shared round budget still stops the scan.
            size_t pair_limit = deps.size() == 2 ? 1 : 8;
            size_t tried = 0;
            for (size_t i = 0; i < deps.size() && tried < pair_limit; ++i) {
                for (size_t j = i + 1; j < deps.size() && tried < pair_limit; ++j) {
                    ++tried;
                    Value a = deps[i], b = deps[j];
                    auto left = replacements(a, cut), right = replacements(b, cut);
                    auto ra = g.at(a), rb = g.at(b);
                    for (auto x : left) for (auto y : right) {
                        g[a] = x;
                        g[b] = y;
                        if (accept() || budget <= 0) return best;
                    }
                    g[a] = ra;
                    g[b] = rb;
                    if (budget <= 0) return best;
                }
            }
        }
#else
        // Enumerate one-step new helpers. Join inverse expressions for live
        // results on that helper, allowing a single new operation to serve two goals.
        std::unordered_map<Value, std::vector<Recipe>> build;
        for (size_t i = 0; i < pool.size(); ++i) for (size_t j = 0; j <= i; ++j) {
            Value a = std::max(pool[i], pool[j]), b = std::min(pool[i], pool[j]);
            for (char op : {'+', '-', '*', '/'}) {
                Value h = calculate(op, a, b);
                if (h && !g.count(h) && build[h].size() < 3) build[h].push_back({op,a,b});
            }
        }
        using Rewrite = std::pair<Value, Recipe>;
        std::unordered_map<Value, std::vector<Rewrite>> consumers;
        std::vector<Value> helpers;
        for (Value d : live) for (Value x : pool) {
            if (x == d) continue;
            for (auto r : inverses(d, x)) {
                Value h = r.a == x ? r.b : r.a;
                if (!build.count(h)) continue;
                auto& uses = consumers[h];
                if (uses.empty()) helpers.push_back(h);
                uses.push_back({d,r});
            }
        }
        // Try joint substitutions before single-chain shortening. The full
        // dependency traversal rejects cycles and removes unused computations.
        for (bool pair : {true, false}) for (Value h : helpers) {
            auto& uses = consumers.at(h);
            if (pair && uses.size() < 2) continue;
            for (auto recipe : build.at(h)) {
                g[h] = recipe;
                for (size_t i=0; i<uses.size(); ++i) {
                    auto [a, ra] = uses[i];
                    if (recipe.a == a || recipe.b == a) continue;
                    auto old = g.at(a);
                    g[a] = ra;
                    if (!pair && (accept() || budget <= 0)) return best;
                    if (pair) for (size_t j=0; j<i; ++j) {
                        auto [b, rb] = uses[j];
                        if (a == b || recipe.a == b || recipe.b == b) continue;
                        auto other = g.at(b);
                        g[b] = rb;
                        if (accept() || budget <= 0) return best;
                        g[b] = other;
                    }
                    g[a] = old;
                }
                g.erase(h);
            }
        }
#endif
        return best;
    }
};
#include "main.inc"
