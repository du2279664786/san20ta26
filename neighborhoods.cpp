// New local searches using the pinned Hansen/Wang tape, evaluator and allocator.
// Ideas: KuantumKnight/Santa2026 closure-pair and recipes. No upstream code loaded at run time.
#include "common.inc"
    Tape improve(const std::vector<Tape>& tapes) {
        Tape best = tapes.front();
        int total_budget = std::max(1, rounds);
        for (size_t ti = 0; ti < tapes.size() && total_budget > 0; ++ti) {
            int tape_budget = std::max(1, total_budget / int(tapes.size() - ti));
            Graph g = graph_from(tapes[ti]);
            std::vector<Value> live;
            if (!order_for(g, targets, live) || live.size() > 600) continue;
            g = live_only(g, live);
            std::vector<Value> pool = starts;
            pool.insert(pool.end(), live.begin(), live.end());
            std::shuffle(live.begin(), live.end(), rng);
            std::shuffle(pool.begin(), pool.end(), rng);
            int used_on_tape = 0;
            auto accept = [&]() {
                ++used_on_tape;
                --total_budget;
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
                std::shuffle(out.begin(), out.end(), rng);
                return out;
            };
            std::vector<Value> cuts;
            for (Value cut : live) {
                if (!fixed.count(cut) && users[cut].size() >= 2) cuts.push_back(cut);
            }
            int cut_remaining = tape_budget;
            for (size_t ci = 0; ci < cuts.size() && cut_remaining > 0 && total_budget > 0; ++ci) {
                Value cut = cuts[ci];
                int cut_cap = std::min(cut_remaining, std::max(8, cut_remaining / int(cuts.size() - ci)));
                std::vector<Value> deps(users[cut].begin(), users[cut].end());
                std::shuffle(deps.begin(), deps.end(), rng);
                // Two users keep the original pair. A wider node tries a few pairs
                // instead of being skipped, and per-cut/per-pair caps prevent starvation.
                size_t pair_limit = deps.size() == 2 ? 1 : 8;
                std::vector<std::pair<Value, Value>> pairs;
                for (size_t i = 0; i < deps.size() && pairs.size() < pair_limit; ++i) {
                    for (size_t j = i + 1; j < deps.size() && pairs.size() < pair_limit; ++j) {
                        pairs.push_back({deps[i], deps[j]});
                    }
                }
                int cut_left = cut_cap;
                for (size_t pi = 0; pi < pairs.size() && cut_left > 0 && total_budget > 0; ++pi) {
                    auto [a, b] = pairs[pi];
                    int pair_left = std::min(cut_left, std::max(4, cut_left / int(pairs.size() - pi)));
                    auto left = replacements(a, cut), right = replacements(b, cut);
                    auto ra = g.at(a), rb = g.at(b);
                    bool stop_pair = false;
                    for (auto x : left) {
                        for (auto y : right) {
                            g[a] = x;
                            g[b] = y;
                            --pair_left;
                            --cut_left;
                            --cut_remaining;
                            if (accept()) return best;
                            if (pair_left <= 0 || cut_left <= 0 || total_budget <= 0) {
                                stop_pair = true;
                                break;
                            }
                        }
                        if (stop_pair) break;
                    }
                    g[a] = ra;
                    g[b] = rb;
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
            std::shuffle(helpers.begin(), helpers.end(), rng);
            for (Value h : helpers) {
                auto& uses = consumers.at(h);
                std::shuffle(uses.begin(), uses.end(), rng);
            }
            // Reserve budget for both joint substitutions and single-chain shortening,
            // and divide each phase fairly across helpers so one dense helper cannot starve the rest.
            int pair_phase_cap = (tape_budget * 7) / 10;
            for (bool pair : {true, false}) {
                std::vector<Value> phase_helpers;
                for (Value h : helpers) {
                    if (!pair || consumers.at(h).size() >= 2) phase_helpers.push_back(h);
                }
                int phase_left = pair ? pair_phase_cap : std::max(0, tape_budget - used_on_tape);
                for (size_t hi = 0; hi < phase_helpers.size() && phase_left > 0 && total_budget > 0; ++hi) {
                    Value h = phase_helpers[hi];
                    int helper_left = std::min(phase_left, std::max(4, phase_left / int(phase_helpers.size() - hi)));
                    auto& uses = consumers.at(h);
                    bool stop_helper = false;
                    for (auto recipe : build.at(h)) {
                        g[h] = recipe;
                        for (size_t i = 0; i < uses.size() && !stop_helper; ++i) {
                            auto [a, ra] = uses[i];
                            if (recipe.a == a || recipe.b == a) continue;
                            auto old = g.at(a);
                            g[a] = ra;
                            if (!pair) {
                                --helper_left;
                                --phase_left;
                                if (accept()) return best;
                                if (helper_left <= 0 || phase_left <= 0 || total_budget <= 0) {
                                    stop_helper = true;
                                }
                            } else {
                                for (size_t j = 0; j < i; ++j) {
                                    auto [b, rb] = uses[j];
                                    if (a == b || recipe.a == b || recipe.b == b) continue;
                                    auto other = g.at(b);
                                    g[b] = rb;
                                    --helper_left;
                                    --phase_left;
                                    if (accept()) return best;
                                    g[b] = other;
                                    if (helper_left <= 0 || phase_left <= 0 || total_budget <= 0) {
                                        stop_helper = true;
                                        break;
                                    }
                                }
                            }
                            g[a] = old;
                        }
                        g.erase(h);
                        if (stop_helper) break;
                    }
                }
            }
#endif
        }
        return best;
    }
};
#include "main.inc"
