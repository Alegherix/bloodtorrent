# Our changes to Blood's packages

`pkg/ui` and `pkg/abi` are copies from tag v0.0.23, without tests, examples and the other systems, and with the test entries taken out of their `package.blood`. Each file here is one change to them, already applied. Apply them in order to a new copy with `patch -p1 < patches/FILE`.

| File | What | From |
|---|---|---|
| `1-fractional-scale.diff` | Sharp at scales such as 1.25: the buffer gets the compositor's exact scale | <https://github.com/anomalyco/blood/issues/175#issuecomment-8039322698>: "You may use it freely under the licence of the project". The limit on the window's size is ours. The four protocol files have their own notice, which must stay |
| `2-fallback-fonts.diff` | Japanese, Korean, Arabic, Hindi, Thai and mathematical letters: seven more fallback fonts, and text is split by font before it is shaped | Ours |

With patch 2 text may only be measured on the thread that draws: measuring text that needs a fallback font uses the drawing state without a lock.
