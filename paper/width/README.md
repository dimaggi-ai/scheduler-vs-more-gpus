# How often attempts exceed one domain

[J] Capacity planners can use this offline study to check the comparison in the accompanying manuscript. Changing the threshold is a demand sensitivity check. No topology information is inferred.

[S] **DERIVED · historical attempts.** Input checked 2026-12-13. [Input at the original revision](https://github.com/dimaggi-ai/scheduler-vs-more-gpus/blob/2eff691e6591ff4dbdc92071e3a9c42388a973cd/results/philly-validation.json) · [MIT](https://github.com/dimaggi-ai/scheduler-vs-more-gpus/blob/2eff691e6591ff4dbdc92071e3a9c42388a973cd/LICENSE)

[S] Derived from MSR Project Fiddle (full attribution in the linked input), [Philly](https://github.com/msr-fiddle/philly-traces/tree/29a1b87fa2d9ed80b83c9e3a37f3a88d382b031d), Jeon et al., USENIX ATC 2019, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). We converted the repository’s aggregate probabilities to counts by rounding probability × attempts. The upstream data licence governs those data. The raw archive was not redistributed or reprocessed.

[S] Input `results/philly-validation.json` has SHA-256 `c6e26de8aa9a935883f7191a85de20b327cbc791a621c310700db6893747d6e6`. Reproduce from the repository root with Python 3.10+ and the standard library.

```sh
python3 paper/width/run.py
python3 paper/width/run.py --check
python3 -m unittest discover -s paper/width
```

[S] The first command regenerates the local figure and values. The second checks the committed outputs without rewriting them. The tests verify the reference values, reject a changed input and check recovery. No admission or infrastructure action is performed.
