| model | condition | exact ID | name | number | set total | p50 s | max s |
|---|---|---|---|---|---|---|---|
| qwen3.6-35b-a3b-fp8 | clean | 26/30 | 29 | 27 | 30 | 2.5 | 3.36 |
| qwen3.6-35b-a3b-fp8 | glasses | 18/30 | 28 | 21 | 25 | 2.68 | 2.84 |
| qwen3.8-flash-next-nvfp4 | clean | 26/30 | 28 | 28 | 30 | 2.04 | 2.62 |
| qwen3.8-flash-next-nvfp4 | glasses | 19/30 | 27 | 23 | 23 | 2.64 | 3.13 |
| qwen3vl-30b-a3b-fp8 | clean | 23/30 | 28 | 24 | 25 | 1.91 | 2.4 |
| qwen3vl-30b-a3b-fp8 | glasses | 19/30 | 28 | 22 | 22 | 2.06 | 2.19 |

Full pipeline through the running API (glasses-quality photos):

| setup | exact printing | wrong but confident (>=0.75) | p50 s | max s |
|---|---|---|---|---|
| final-qwen3vl+dinov3 | 28/30 | 0 | 6.64 | 7.36 |
| qwen3.6-35b-a3b-fp8 | 20/30 | 0 | 8.35 | 14.67 |
| qwen3.8-flash-next-nvfp4 | 23/30 | 1 | 8.87 | 9.65 |
| qwen3vl+dinov3-match | 27/30 | 1 | 7.37 | 9.6 |
| qwen3vl+dinov3-match-warm | 27/30 | 1 | 6.64 | 7.09 |
| qwen3vl-30b-a3b | 22/30 | 0 | 7.2 | 8.58 |
