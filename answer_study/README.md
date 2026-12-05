# Emotion-adaptive study guides

The local app presents five study questions in six formats. A sustained change in the facial-expression signal can trigger the model to score the available formats. Readers can keep a suggestion, go back, or select a format themselves.

From the repository root, run the demo with the supplied model and simulated sensor:

```powershell
python answer_study/run.py agent --policy model --sensors mock --no-log
```

Open [Study guides](http://127.0.0.1:8770/demo/), read a guide, and press **Ctrl+Shift+F** to simulate a frown. The model may switch or keep the current format. To use the webcam, stop the simulated server with Ctrl+C and replace `--sensors mock` with `--sensors config`. The five guides run locally without an API key. On a fresh machine install the packages in `requirements.txt` from this directory and install EyeTrax with `python -m pip install --no-deps eyetrax`.

## Results

In the original data collection, participants answered 188 of 260 quizzes correctly (72.3%), reported mean satisfaction of 5.52/7, and spent a median 30.87 seconds reading per question. These describe the original study before deployment of the trained selector.

The deployed model was evaluated on 253 questions from 49 recorded participant groups. The emotion model and the context-only model each picked the preferred format on 96 questions (37.9%). The popularity baseline matched on 112 (44.3%). Choosing uniformly from the formats actually seen would average 30.1%. The [demo results](http://127.0.0.1:8770/demo/#results) read the metrics from the active model. These are offline preference results.

Four archives contained 52 completed sessions, 260 questions and 774 changes. P10 had no adaptation log. P58 and P59 reused the recorded participant IDs from P33 and P34. We preserved each session's choice sets and kept matching IDs in the same fold. The five outer folds hold out whole participant groups. Three inner folds select the label source and regularization using only the training participants. The final selector uses stated preferences and C=0.005. Emotion estimates and question context are available before the decision. Reported preferences and satisfaction are used only during training or evaluation.

To reproduce training, pass the four archives to `python answer_study/train_archives.py`. The script writes the model and matching evaluation metadata under `answer_study/models/genui_policy.*`. The earlier all-label model and evaluation remain under the repository's top-level `models/` directory.

## Compare the policies with new participants

```powershell
python answer_study/run.py session --participant P101 --comparison
python answer_study/comparison_results.py
```

Give each new participant a unique ID. Each session randomly assigns the trained or popularity policy, applies the same trigger and switch criteria, and stores the assignment and model fingerprint. Keep the model fixed throughout the comparison. The report includes completed non-pilot comparison sessions, weights participants equally, and reports quiz accuracy, mean reading time, and satisfaction separately for each arm. Pilot sessions can use `--pilot --fast --sensors mock --windowed`.

The implementation builds on the project's `asw` branch at `31c25b96e560025c4ddcd7fc594c9229056c1725`.
