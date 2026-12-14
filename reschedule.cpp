// Uses Wang Jakie's Apache-2.0 Puzzle and tape interface from Hansen's pinned checkout.
#include <cmath>
#include "common.inc"

    // Search topological orders of a shorter expression graph. A terminal output
    // needs a writable slot at its birth even when its lifetime is zero.
    bool schedule(const Graph& g, std::vector<Value> order, Tape& out, int budget) {
        if (allocate(g, order, out)) return true;
        const int n = int(order.size()), k = int(starts.size());
        std::unordered_map<Value,int> idx;
        for (int i=0; i<k; ++i) idx[starts[i]]=n+i;
        for (int i=0; i<n; ++i) idx[order[i]]=i;
        std::vector<int> a(n), b(n), pos(n+k,-1), seq(n), count(n+k);
        std::vector<std::vector<int>> users(n+k);
        for (int i=0;i<n;++i) {
            auto r=g.at(order[i]);
            a[i]=idx.at(r.a); b[i]=idx.at(r.b);
            users[a[i]].push_back(i); users[b[i]].push_back(i);
            pos[i]=seq[i]=i;
        }
        std::vector<int> demand(n+k);
        for(int i=0;i<n+k;++i) demand[i]=int(users[i].size());
        auto cost=[&](){
            count=demand;
            int live=0, total=0;
            for(int i=n;i<n+k;++i) live+=count[i]!=0;
            for(int v:seq){
                live-=--count[a[v]]==0;
                live-=--count[b[v]]==0;
                int excess=live+1-registers;
                total+=excess>0 ? 16*excess*excess : (excess==0 ? 3 : (excess==-1 ? 1 : 0));
                live+=count[v]!=0;
            }
            return total;
        };
        auto move=[&](int i,int j){
            int v=seq[i], d=(j>i?1:-1);
            for(;i!=j;i+=d) {seq[i]=seq[i+d]; pos[seq[i]]=i;}
            seq[j]=v; pos[v]=j;
        };
        int current=cost(), low=current;
        auto best=seq;
        std::vector<Value> trial(n);
        for(int t=0;t<budget;++t){
            if (t%50000==0){
                seq=best; current=low;
                for(int i=0;i<n;++i) pos[seq[i]]=i;
            }
            int i=rng()%n,v=seq[i];
            int left=1+std::max(pos[a[v]],pos[b[v]]),right=n-1;
            for(int u:users[v]) right=std::min(right,pos[u]-1);
            if(left>=right)continue;
            int j=left+rng()%(right-left+1);
            if(i==j)continue;
            move(i,j);
            int c=cost();
            if(c<low || c<100){
                if (c<low) {low=c; best=seq;}
                for(int h=0;h<n;++h)trial[h]=order[seq[h]];
                if(allocate(g,trial,out))return true;
            }
            double temp=20.0*std::exp(-4.*(t%50000)/50000.);
            if(c<=current || rng()<rng.max()*std::exp((current-c)/temp))current=c;
            else move(j,i);
        }
        return false;
    }

    Tape improve(const std::vector<Tape>& tapes) {
        Tape best=tapes.front(), candidate;
        std::vector<Value> values=starts;
        std::unordered_set<Value> seen(starts.begin(),starts.end());
        for(auto& tape:tapes) {
            std::vector<Value> regs(registers);
            std::copy(starts.begin(),starts.end(),regs.begin());
            for(auto [op,a,b,d]:tape){
                Value v=calculate(op,regs[a],regs[b]);
                regs[d]=v;
                if(seen.insert(v).second) values.push_back(v);
            }
        }
        // Enumerate all arithmetic identities inside the union of parent values.
        const int n=int(values.size()), k=int(starts.size());
        if(n>600)return best;
        std::unordered_map<Value,int> idx;
        for(int i=0;i<n;++i)idx[values[i]]=i;
        struct Edge {int a,b,d;char op;};
        std::vector<std::vector<Edge>> edges(n);
        for(int i=0;i<n;++i)for(int j=0;j<=i;++j){
            int a=values[i]>=values[j]?i:j,b=i+j-a;
            for(char op:{'+','-','*','/'}){
                auto f=idx.find(calculate(op,values[a],values[b]));
                if(f!=idx.end() && f->second>=k && f->second!=a && f->second!=b)
                    edges[f->second].push_back({a,b,f->second,op});
            }
        }
        std::vector<bool> fixed(n);
        for(Value t:targets)fixed[idx.at(t)]=true;
        int fuel=rounds;
        auto attempt=[&](int banned,int tries){
            std::vector<bool> ready(n);
            for(int i=0;i<k;++i)ready[i]=true;
            std::vector<Edge> plan;
            bool changed=true;
            while(changed){
                changed=false;
                for(int i=k;i<n;++i)if(i!=banned&&!ready[i]){
                    for(auto e:edges[i])if(ready[e.a] && ready[e.b]){
                        ready[i]=true;changed=true;plan.push_back(e);break;
                    }
                }
            }
            std::vector<bool> needed=fixed;
            for(int i=k;i<n;++i)if(fixed[i]&&!ready[i])return false;
            std::vector<Value> order;
            for(auto it=plan.rbegin();it!=plan.rend();++it)if(needed[it->d]){
                needed[it->a]=needed[it->b]=true;
                order.push_back(values[it->d]);
            }
            if(order.size()>=best.size())return false;
            std::reverse(order.begin(),order.end());
            Graph g;
            for(auto e:plan)if(needed[e.d])g[values[e.d]]={e.op,values[e.a],values[e.b]};
            int budget=std::min(fuel,tries);
            fuel-=budget;
            if(schedule(g,order,candidate,budget))best=candidate;
            return true;
        };
        bool retry=attempt(-1,30000);
        for(int i=k;i<n;++i)if(!fixed[i])attempt(i,10000);
        while(retry && fuel>0 && best.size()==tapes[0].size()){
            for(auto& v:edges)std::shuffle(v.begin(),v.end(),rng);
            if(!attempt(-1,50000))break;
        }
        return best;
    }
};
#include "main.inc"
