using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;

// "Show it how": the user does a task once in the chosen app and can save it
// as a routine. The host watches and decides on this PC what a rule keeps out
// (clients/core/src/demo.rs); here is what the user agrees to and sees. It is
// off until they press "Start showing", every time.
sealed partial class Desktop {
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr window, int command);
    const byte DoneShowing = 5;

    // What is being shown, from the question on; null: nothing is.
    string teachRequest, teachName, teachApp;
    // The saved routine that the next offer is a new version of; null: none.
    string routineName;
    Dictionary<string,object> review;
    string teachEnd;
    int shown;

    // The one line the user reads before it starts.
    static string TeachNotice(string app) {
        return "Recorded: the names of the buttons, menus and fields you click in " + app + ", and which words of your request you type in a search field. " +
            "Never recorded: anything else you type, what fields contain, passwords, sign-ins, payments, dialogs, other apps or pictures of your screen.";
    }

    void ConfigureTeach() {
        Click("ShowHow", () => AskToShow(Prompt.Text, ChosenApp()));
        Click("ShowAgain", () => AskToShow(routineRequest, teachApp));
        Click("TeachStart", async () => await Showing());
        Click("TeachDone", async () => {
            ShowPart("TeachDone", false);
            await Forward(DoneShowing, new byte[0]);
        });
        Click("TeachCancel", () => { if (active != null) StopActive(); else CloseTeach(); });
        Target.SelectionChanged += delegate { UpdateTeach(); };
        UpdateTeach();
    }

    string ChosenApp() {
        return Model != "fake:demo" && Target.SelectedIndex > 0 ? Target.SelectedItem.ToString() : null;
    }

    void UpdateTeach() { ShowPart("ShowHow", ChosenApp() != null); }

    void ShowPart(string name, bool visible) {
        Get<FrameworkElement>(name).Visibility = visible ? Visibility.Visible : Visibility.Collapsed;
    }

    // Asks first. "run X" means the saved routine X: its request, its name.
    void AskToShow(string text, string app) {
        if (active != null) return;
        text = (text ?? "").Trim();
        if (app == null) { Log.Text = "Pick the app you want to show it in first."; return; }
        if (text.Length == 0) { Log.Text = "First type what you are going to show, for example: play tame impala"; Prompt.Focus(); return; }
        var saved = settings.Asked(text);
        teachName = saved == null ? Settings.RoutineName(text) : saved.Name;
        teachRequest = saved == null ? text : saved.Request ?? text;
        teachApp = app;
        Label("TeachTitle", "Show how to: " + teachRequest);
        Label("TeachText", TeachNotice(app));
        Label("TeachNote", "Nothing is watched until you press Start showing. Afterwards you see the steps and choose whether to save them.");
        ShowPart("TeachStart", true);
        ShowPart("TeachDone", false);
        ShowPart("Teach", true);
        ShowPart("ShowAgain", false);
    }

    void CloseTeach() {
        teachRequest = null;
        ShowPart("Teach", false);
    }

    async System.Threading.Tasks.Task Showing() {
        if (active != null || teachRequest == null) return;
        if (speech != null || micTest != null || localVoice != null) { Label("TeachNote", "Finish dictation or the microphone test first."); return; }
        string app = teachApp, model = Model;
        int process;
        if (model == "fake:demo" || !model.Contains(":")) { Label("TeachNote", "Choose an AI in Settings (the gear) first. It is not asked anything while you show."); return; }
        if (!instances.TryGetValue(app, out process)) { Label("TeachNote", "Pick " + app + " in the app list again."); return; }
        var keys = KeysFor(null);
        Brain brain;
        try { brain = EnsureBrain(model, keys, null); }
        catch (ArgumentException e) { Label("TeachNote", e.Message); return; }
        BeginShowing();
        using (active = new Session(HearShown, brain)) {
            try {
                Compact(true);
                await active.Run(new Request { Model = model, Keys = keys, Mode = "dry-run", Target = app, ProcessId = process, Teach = teachRequest });
            } catch (OperationCanceledException) { teachEnd = "canceled"; }
            catch (Exception e) { teachEnd = e.Message; }
            Compact(false);
            Busy(false);
        }
        active = null;
        EndShowing();
        if (warm != null && !warm.Alive) { warm.Dispose(); warm = null; }
    }

    void BeginShowing() {
        live = stopped = false;
        reportedWait = true;  // no first action to wait for
        routineOffer = review = null;
        teachEnd = null;
        shown = 0;
        ShowPart("SaveRoutine", false);
        ShowPart("TeachStart", false);
        Label("TeachNote", "Getting ready. Please wait a moment…");
        if (buddy != null && buddy.IsVisible) buddy.Close();
        buddy = new Companion();
        buddy.Wear(settings);
        Busy(true);
        Label("TaskName", teachRequest);
        Log.Text = "";
        tray.Text = "Glidepath · watching you";
    }

    // The host's lines while the user shows a task.
    void HearShown(Dictionary<string,object> item) {
        object value;
        if (item.TryGetValue("teach", out value)) {
            if ((string)value != "watching") { teachEnd = (string)value; return; }
            Label("Status", "Watching you");
            Label("TeachText", "Do the steps in " + teachApp + " now. Esc twice or Cancel throws everything away.");
            ShowPart("TeachDone", true);
            buddy.Start();
            CountShown(0);
            ToFront(teachApp);
        } else if (item.TryGetValue("shown", out value)) CountShown(Convert.ToInt32(value));
        else if (item.TryGetValue("rule", out value)) {
            Label("TeachNote", (string)value);
            Append((string)value);
            buddy.Tell("Watching you", (string)value);
        } else if (item.TryGetValue("review", out value)) review = value as Dictionary<string,object>;
    }

    void CountShown(int count) {
        shown = count;
        string text = count == 0 ? "No steps yet." : count == 1 ? "1 step so far." : count + " steps so far.";
        Label("TeachNote", text);
        buddy.Tell("Watching you", text);
    }

    void EndShowing() {
        object value = null;
        var plan = review != null && review.TryGetValue("routine", out value) ? value as Dictionary<string,object> : null;
        string reason = review != null && review.TryGetValue("reason", out value) ? value as string : null;
        string end;
        if (plan != null) {
            end = "Not saved yet";
            routineOffer = plan;
            routineName = teachName;
            routineRequest = teachRequest;
            foreach (string line in StepLines(plan)) Append(line);
            Append("This is all that was recorded. Save it to replay it with: run " + teachName);
            OfferRoutine();
        } else {
            end = teachEnd == "canceled" || teachEnd == "timeout" ? "Canceled" : "Nothing saved";
            Append(teachEnd == "canceled" ? "Canceled. Nothing was kept." :
                teachEnd == "timeout" ? "You did not press Done within 5 minutes, so it was thrown away." :
                reason ?? teachEnd ?? "Nothing was recorded.");
        }
        Label("Status", end);
        buddy.Tell(end, end, true);
        tray.Text = "Glidepath";
        CloseTeach();
    }

    // What a plan does, in words, so the user can judge it before saving.
    static List<string> StepLines(Dictionary<string,object> plan) {
        var lines = new List<string>();
        object value;
        var steps = plan.TryGetValue("steps", out value) ? value as IEnumerable : null;
        string[] words = (plan.TryGetValue("request", out value) ? value as string ?? "" : "").Split((char[])null, StringSplitOptions.RemoveEmptyEntries);
        if (steps != null) foreach (object row in steps) {
            var step = row as Dictionary<string,object>;
            if (step == null) continue;
            string action = step["action"] as string, label = step.TryGetValue("label", out value) ? "“" + value + "”" : "";
            string text = action == "plan" ? "The AI does the rest" : action == "submit" ? "Press Enter in " + label :
                action == "focus" ? "Click into " + label : "Press " + label;
            if (action == "type") {
                int first = Convert.ToInt32(step["word"]) - 1, count = step.TryGetValue("words", out value) ? Convert.ToInt32(value) : 1;
                text = "Type “" + string.Join(" ", words, first, count) + "” (from your request) in " + label;
            }
            lines.Add((lines.Count + 1) + ".  " + text);
        }
        return lines;
    }

    void OfferRoutine() {
        var old = settings.Find(routineName);
        Get<Button>("SaveRoutine").Content = old == null ? "Save as routine" : "Save as version " + old.NextVersion;
        ShowPart("SaveRoutine", true);
    }

    // The app the user is about to use, so that their first click is a step
    // and not one that only brings its window forward.
    void ToFront(string app) {
        int id;
        if (!instances.TryGetValue(app, out id)) return;
        try {
            using (var process = Process.GetProcessById(id)) {
                IntPtr window = process.MainWindowHandle;
                if (window == IntPtr.Zero) return;
                if (IsIconic(window)) ShowWindow(window, 9);  // SW_RESTORE
                SetForegroundWindow(window);
            }
        } catch (ArgumentException) { }  // it closed: the host says so
        catch (InvalidOperationException) { }
    }

    // How a replay went, from the planner: counted here, and said in words.
    void Replayed(Dictionary<string,object> item) {
        object value;
        routineName = item["name"] as string;
        string reason = item.TryGetValue("reason", out value) ? value as string : null;
        string step = item.TryGetValue("step", out value) ? " at step " + value : "";
        bool ok = Equals(item["ok"], true), seen = item.TryGetValue("checked", out value) && Equals(value, true);
        var routine = settings.Replayed(routineName, ok, seen, reason);
        if (routine == null) return;
        Save();
        ShowRoutines();
        if (ok) Append(seen ? "✓  Replayed without the AI, and the end looks as expected" : "✓  Replayed without the AI");
        else if (reason == "off") Append("This routine is switched off, so the AI does it. If it is confirmed, you can save the new version.");
        else if (reason == "planned") Append("The recorded steps are done. The AI does the rest");
        else if (SavedRoutine.Why(reason) != null) Append("×  The replay did not finish" + step + ": " + SavedRoutine.Why(reason) + ".");
        if (!ok && routine.Off && reason != "off")
            Append("That was twice in a row, so “" + routine.Name + "” is now switched off. Next time the AI does it, or use Show it how.");
    }

    void ConfigureRoutines() {
        var list = Get<ListBox>("SavedList");
        Click("Routines", () => Toggle("Saved"));
        list.SelectionChanged += delegate { UpdateRoutine(); };
        Click("RoutineUse", () => WithRoutine(r => {
            Prompt.Text = "run " + r.Name;
            Prompt.CaretIndex = Prompt.Text.Length;
            ShowPart("Saved", false);
            Prompt.Focus();
        }));
        Click("RoutineBack", () => WithRoutine(r => { if (r.GoBack()) KeepRoutines(r); }));
        Click("RoutineSwitch", () => WithRoutine(r => { r.Switch(!r.Off); KeepRoutines(r); }));
        ShowRoutines();
    }

    void WithRoutine(Action<SavedRoutine> action) {
        var routine = Get<ListBox>("SavedList").SelectedItem as SavedRoutine;
        if (routine != null && active == null) action(routine);
    }

    void KeepRoutines(SavedRoutine selected) {
        Save();
        ShowRoutines();
        Get<ListBox>("SavedList").SelectedItem = selected;
    }

    void ShowRoutines() {
        var list = Get<ListBox>("SavedList");
        list.ItemsSource = null;
        list.ItemsSource = settings.Routines;
        ShowPart("Routines", settings.Routines.Count > 0);
        UpdateRoutine();
    }

    void UpdateRoutine() {
        var routine = Get<ListBox>("SavedList").SelectedItem as SavedRoutine;
        ShowPart("RoutineActions", routine != null);
        if (routine == null) return;
        ShowPart("RoutineBack", routine.Previous != null);
        Get<Button>("RoutineBack").Content = "Go back to version " + routine.PreviousVersion;
        Get<Button>("RoutineSwitch").Content = routine.Off ? "Switch on" : "Switch off";
    }
}
