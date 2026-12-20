# Speed sign reader model

`speed_limit_reader.mnn` is FrogPilot's camera speed limit sign reader, copied unchanged from
FrogAi/FrogPilot (branch FrogPilot-Testing, commit 2c26c8cacbc46a194c1cb65cd0a9b2ce5404935b,
file frogpilot/assets/models/speed_limit_reader.mnn,
sha256 ae5a41d22a81eccafda57675513ea7ef5ad8e50fc83214dfc59d601ed13b50e8).

FrogPilot is released under the MIT License:

  Copyright (c) 2018, Comma.ai, Inc.

  Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
  documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
  rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
  persons to whom the Software is furnished to do so, subject to the following conditions:

  The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
  Software.

  THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
  WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
  COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
  OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

The model runs on the MNN runtime in openpilot/third_party/mnn_py (Alibaba MNN 3.6.1, Apache License 2.0,
see mnn-3.6.1.dist-info/licenses there), also as vendored by FrogPilot.

Differences from FrogPilot: the model is never downloaded or updated from FrogPilot's servers, and no sign photos,
locations or readings are captured or sent anywhere. Readings stay on the comma.
