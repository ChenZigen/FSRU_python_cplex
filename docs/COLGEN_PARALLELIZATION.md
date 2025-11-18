# Column Generation Iteration Parallelization Design (Technical Draft)

## 1. Background and Goals
- Background: The current workflow uses a Column Generation loop of Master LP + Pricing Subproblem. Logs show each round first solves the master LP root node with CPLEX (including preprocessing/aggregation), then enters "Start column generation iterations".
- Goal: Without changing the optimization modeling essence, parallelize the pricing phase to reduce per-iteration time and improve overall convergence speed, while maintaining stability and reproducibility.
- Constraints: Core files are currently prohibited from modification (`run_solver.py` / `simulate_mc_queue.py` / `solver_core_unified.py`). This document provides design and change recommendations only; no code changes. Implementation can follow this document later if allowed.

## 2. Current State and Bottlenecks (based on code and logs)
- Master: solved by CPLEX with parameters like `Threads=4`, `TimeLimit=21600`. After adding new columns, the LP is re-solved, forming the outer iteration loop.
- Pricing: Given current master duals and cost structure, generate negative candidate columns (reduced cost < 0) for each vessel/resource/path family. Evidence suggests serial or "everyone participates" queues; no parallel markers observed.
- Stopping criteria: `time_limit`, `max_iterations`, `max_cols`, `rp_tol`, `stall` (forced full pricing when iteration stalls).
- Bottlenecks:
  - Single-round pricing is slow (especially under strategies that let all vessels participate without periodic full pricing).
  - Master thread count is fixed and may mismatch with outer parallelism (outer 48 concurrency + CPLEX 4 threads), increasing scheduling/cache pressure.
  - Each round generates few columns (`max-cols` small); with strict `rp-tol`, iteration count increases and total runtime goes up.

## 3. Parallelization Opportunities
- Horizontal parallelism (recommended): shard the pricing subproblem by entity (vessels/resources/path families), build and solve submodels independently, and return candidate columns with reduced costs.
- Vertical parallelism: use CPLEX multithreading inside a single subproblem (already via `Threads`), usually with limited benefit; be cautious when combining with horizontal parallelism to avoid CPU oversubscription.
- Batch submission: deduplicate/sort/truncate candidate columns from parallel pricing and submit them to the master in a single batch to reduce locking and API overhead.

## 4. Design Options and Trade-offs
- Option A: ThreadPool pricing
  - Pros: shared memory, low construction/communication cost; straightforward to implement in Python.
  - Cons: ensure each pricing subproblem uses an independent CPLEX model object; interactions between CPLEX Python API and the GIL may limit parallelism; thread safety must be strict (update the master only on the main thread).
- Option B: ProcessPool pricing (preferred)
  - Pros: bypass the GIL, better parallelism for C routines and CPLEX; each child process holds an independent CPLEX model, strong isolation.
  - Cons: process startup and serialization overhead; Windows `spawn` overhead requires warm-up and reuse.
- Option C: Async pricing + batch submission
  - Pros: flexible batch scheduling (intra-batch parallelism, inter-batch pipeline); easy to implement forced full pricing or anchor/stall strategies.
  - Cons: higher complexity; careful memory and queue management needed.
- Option D: Hybrid mode (process pool for pricing, a bit of threading inside processes)
  - Pros: balance isolation and throughput; can switch dynamically based on machine resources.
  - Cons: tuning complexity; monitoring and rate limiting required to avoid resource spikes.

## 5. Recommended Plan (minimal viable changes)
- Approach: use a process pool for pricing (B); each subproblem creates a CPLEX model in its own process, solves, and returns columns; the main thread collects and submits.
- Resource mapping:
  - `pricing_parallelism = min(#entities, logical_cores - master_threads - system_reserve)`; typical values 8–16.
  - Keep master `Threads=4~8`; do not set extra CPLEX threads for pricing processes or set to 1 to avoid oversubscription.
- Batch strategy:
  - In each round, choose an active subset of entities (e.g., heuristics with `anchor=4` and `stall=2`) and generate columns in parallel.
  - Deduplicate, sort by reduced cost, and truncate to `commit_batch_max` (e.g., 8/12), then `add_columns` to the master in a single batch.
- Stabilization and reproducibility:
  - Fix random seeds; submission order determined by reduced cost; use stable sort for ties.
  - Use read-only snapshots of duals for sampling/transmission to avoid races.

## 6. Pseudocode (parallelizing `iterate()`)
```python
# Inputs: master (CPLEX), entities (vessels/resources), params
# Output: converged objective and column count

def iterate_parallel(master, entities, params):
    t0 = time.time()
    it = 0
    while not stop_criteria(it, t0, params):
        # 1) Solve master and capture duals
        master.solve()
        duals = snapshot_duals(master)

        # 2) Choose entities participating this round (anchor/stall/strategy)
        active = select_entities(entities, it, params)

        # 3) Parallel pricing (process pool)
        tasks = []
        with ProcessPool(max_workers=params.pricing_parallelism) as pool:
            for e in active:
                tasks.append(pool.submit(run_pricing_subproblem, e, duals, params))
            cand_columns = []
            for fut in as_completed(tasks, timeout=params.pricing_timeout):
                try:
                    cols = fut.result()  # collection of columns with pattern and reduced_cost
                    cand_columns.extend(cols)
                except Exception:
                    continue

        # 4) Aggregate/deduplicate/sort/truncate
        uniq = deduplicate(cand_columns)
        good = [c for c in uniq if c.reduced_cost < -params.rp_tol]
        good.sort(key=lambda c: c.reduced_cost)  # smaller is better
        commit = good[:params.commit_batch_max]

        # 5) Submit batch and re-solve master
        if not commit:
            handle_stall(params, it)
            if stall_too_long(params):
                break
            continue
        add_columns(master, commit)
        it += 1

    return collect_stats(master)
```

## 7. Interface and Parameter Suggestions (minimal additions)
- New parameters:
  - `pricing_parallelism`: pricing parallelism (default `min(#entities, 8)`).
  - `commit_batch_max`: max columns to submit per round (default 8/12).
  - `pricing_timeout`: maximum wait time for parallel pricing.
  - `pricing_strategy`: `none|anchor|all|adaptive` (entity selection strategy).
  - `rp_tol` (existing): recommended to loosen (`5e-6/1e-5`) when using batched submissions to speed convergence.
  - `master_threads` and `pricing_threads`: control CPLEX thread counts separately to avoid oversubscription.
- API location and changes:
  - Add parallel scheduling and batch submission to `iterate()` in `solver_core_unified.py`.
  - Pricing subproblem function should build a standalone CPLEX model and only depend on dual snapshots.
  - Ensure the master model is only updated on the main thread/process (avoid sharing CPLEX handles).

## 8. Parallel Safety and Consistency Notes
- CPLEX handle isolation: each pricing subproblem uses an independent `cplex.Cplex()` instance; do not share the master object across threads/processes.
- Data consistency: use immutable snapshots for duals and cost parameters; pack them before dispatching tasks.
- Result merge: perform on the main thread to avoid races; sorting + dedup ensures stable output order.
- Reproducibility: fixed random seeds; log submission order and reduced costs; hash candidate columns if needed for reproduction.

## 9. Expected Performance and Upper Bounds
- Expected gains: with enough entities and complex subproblems, horizontal parallelism can yield 2×–4× speedup per iteration; overall convergence improves with proper `commit_batch_max` and `rp_tol`.
- Upper bounds:
  - Number and diversity of subproblems (too few or highly correlated reduce parallel gains).
  - Frequency and cost of re-solving the master LP; too small `commit_batch_max` increases iterations.
  - Process pool overhead (Windows) and serialization cost in column merging.

## 10. Monitoring and Evaluation
- Metrics:
  - `runtime_sec` (total time), `iterations`, `columns_total`
  - Per-iteration: candidate count, submitted count, master solve time, pricing time distribution
  - Resources: CPU avg/peak, memory usage, disk/network throughput (use existing `tools/sys_monitor.py`)
- Comparative experiments:
  - Baseline (serial pricing) vs. parallel pricing (vary parallelism and batch size)
  - Convergence curves and reduced cost distributions under fixed `rp_tol`/`max-cols`

## 11. Risks and Rollback Strategy
- Risks:
  - License/thread limitations: multiple concurrent CPLEX models may be restricted by licensing (confirm needed).
  - Oversubscription: outer parallelism plus CPLEX threads cause context switching and jitter.
  - Non-determinism: different submission orders may lead to path selection differences (mitigate via sorting/dedup).
  - Memory bloat: too many generated columns or not removing duplicates quickly.
- Rollback:
  - Reduce `pricing_parallelism` and `commit_batch_max`.
  - Switch to ThreadPool mode.
  - Enable "async pricing, serial submission" only to reduce risk.

## 12. Incremental Adoption Path (recommended)
- Phase A (zero-change assessment):
  - Strengthen logging/monitoring: record pricing time and candidate counts per round; keep current parameters to identify bottlenecks.
- Phase B (small-change PoC):
  - Without touching the master, develop an external parallel pricer (single-file module) with stub interfaces to validate parallel candidate generation and merge performance (sandbox).
- Phase C (inline integration):
  - Embed the PoC into `iterate()`, introduce minimal parameters and safety mechanisms; feature-toggle, default off, then validate.
- Phase D (full optimization):
  - Tune parallelism, batch sizes, and `rp_tol` based on monitoring/experiments; improve logging and reproducibility tools.

## 13. External Alternatives under "no core file changes"
- External multi-process wrapper:
  - Shard data (e.g., vessel subsets) and call `run_solver.py` for parallel probing (candidate snapshots), merge externally, then converge under the baseline mode.
  - While not "truly parallel pricing in a single iteration", this validates the potential gains and stability of parallel candidate generation.
- Parameter and strategy optimization:
  - Increase `--max-cols` and relax `--rp-tol` to reduce iteration count.
  - Use `anchor` or `adaptive` grouping strategies to reduce participating entities per round and increase per-round throughput.

## 14. Action Items (pre-implementation)
- Confirm licensing and thread safety: policy and support for multiple concurrent CPLEX models.
- Improve monitoring: output per-iteration pricing time, candidate counts, and reduced cost distributions.
- PoC checklist:
  - Parallel pricer prototype (process pool)
  - Column object serialization and dedup module
  - Batch submission adapter (main thread)
  - Stabilization tools (sorting/seed/hash)

—
If you'd like me to implement the PoC or inline integration based on this design, please specify the allowed change scope and file list. I will adhere to minimal changes and include detailed logging and rollback plans.