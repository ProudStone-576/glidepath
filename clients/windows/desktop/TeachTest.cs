using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;

// The app's side of routines and "Show it how": what is kept and counted, and
// what the user sees, with the lines the host would send. No app is watched.
sealed partial class Desktop {
    static Dictionary<string,object> PlanOf(string json) {
        return new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(json);
    }

    static Dictionary<string,object> SearchPlan(string field) {
        return PlanOf("{\"request\":\"play tame impala\",\"target\":\"Player\",\"steps\":[" +
            "{\"action\":\"press\",\"role\":\"button\",\"label\":\"Library\"}," +
            "{\"action\":\"type\",\"role\":\"field\",\"label\":\"" + field + "\",\"word\":2,\"words\":2}," +
            "{\"action\":\"submit\",\"role\":\"field\",\"label\":\"" + field + "\"},{\"action\":\"plan\"}]," +
            "\"before\":[{\"role\":\"field\",\"title\":\"" + field + "\"}]}");
    }

    static void RoutineCheck(Dictionary<string,bool> checks, string path) {
        // As version 0.2 wrote it: no version, no counts, no conditions.
        File.WriteAllText(path, "{\"Model\":\"openai:gpt-6-luna\",\"Routines\":[{\"Name\":\"open mail\",\"Plan\":{\"request\":\"open mail\",\"target\":\"Mail\"," +
            "\"steps\":[{\"action\":\"press\",\"role\":\"button\",\"label\":\"Inbox\"}]}},null,{\"Plan\":{}}]}");
        var s = Settings.Load(path);
        var old = s.Find("Open Mail");
        var row = s.RoutineRows()[0] as Dictionary<string,object>;
        checks.Add("a routine from before versions loads and runs", s.Routines.Count == 1 && old != null && old.Version == 1 && !old.Off && old.Previous == null &&
            row.Count == 2 && (string)row["name"] == "open mail" && ((Dictionary<string,object>)row["plan"]).Count == 3);
        checks.Add("run <name> finds it", s.Asked("run open mail") == old && s.Asked(" RUN  open   Mail. ") == old && s.Asked("open mail") == null && s.Asked("run open") == null && s.Asked(null) == null);
        checks.Add("run <name> with other words finds it too", s.Asked("run open mail with blue mugs") == old && s.Asked("run open mail with a with b.") == old &&
            s.Asked("run open with mail") == null && s.Asked("run with mail") == null && s.Asked("run open mail with") == null);

        s.Replayed("open mail", true, true, null);
        s.Replayed("open mail", true, false, null);
        checks.Add("only a confirmed end counts as confirmed", old.Worked == 1 && old.Failed == 0);
        s.Replayed("open mail", false, false, "interface_changed");
        foreach (var no in new[] { "stopped", "planned", "off", null, "something new" }) s.Replayed("open mail", false, false, no);
        checks.Add("a stop by the user is no failure", old.Failed == 1 && !old.Off && old.LastFailure == "interface_changed");

        old.Switch(false);
        s.Replayed("open mail", false, false, "postcondition");
        s.Replayed("open mail", false, false, "stopped");
        checks.Add("one misfit does not switch it off", !old.Off);
        s.Replayed("open mail", false, false, "precondition");
        checks.Add("two in a row switch it off", old.Off && s.Routines.Contains(old) && old.LastFailure == "precondition");
        s.Save(path);
        s = Settings.Load(path);
        old = s.Find("open mail");
        row = s.RoutineRows()[0] as Dictionary<string,object>;
        checks.Add("switched off is kept, and the host hears it", old.Off && old.Failed == 3 && old.Worked == 1 && Equals(row["off"], true) && row.ContainsKey("plan"));

        old.Switch(false);
        s.Replayed("open mail", false, false, "interface_changed");
        s.Replayed("open mail", true, false, null);
        s.Replayed("open mail", false, false, "interface_changed");
        checks.Add("a good replay in between starts the count again", !old.Off);
        old.Switch(false);
        for (int i = 0; i < 3; i++) s.Replayed("open mail", false, false, i == 1 ? "failed" : "refused");
        checks.Add("a refused step never switches it off", !old.Off && old.LastFailure == "refused");
        checks.Add("an unknown routine is not counted", s.Replayed("no such", false, false, "failed") == null);

        old.Switch(true);
        s.SaveRoutine("OPEN MAIL", SearchPlan("Search"));
        var next = s.Find("open mail");
        checks.Add("a new version keeps the one before", s.Routines.Count == 1 && next.Version == 2 && next.PreviousVersion == 1 && next.Previous == old.Plan &&
            !next.Off && next.Failed == 0 && next.Worked == 0);
        s.Save(path);
        s = Settings.Load(path);
        next = s.Find("open mail");
        next.Replayed(false, false, "failed");
        bool back = next.GoBack();
        checks.Add("going back brings the old steps", back && next.Version == 1 && next.Request == "open mail" && next.PreviousVersion == 2 && next.Failed == 0);
        s.SaveRoutine("open mail", SearchPlan("Find"));
        checks.Add("version numbers are not used twice", s.Find("open mail").Version == 3 && s.Find("open mail").PreviousVersion == 1);
        checks.Add("nothing before the first version", !new SavedRoutine().GoBack());
        checks.Add("what is shown is not stored", !new JavaScriptSerializer().Serialize(next).Contains("Detail") && next.Detail.Contains("version 1"));

        checks.Add("the steps in words", StepLines(SearchPlan("Search songs")).SequenceEqual(new[] {
            "1.  Press “Library”", "2.  Type “tame impala” (from your request) in “Search songs”", "3.  Press Enter in “Search songs”", "4.  The AI does the rest" }));
        checks.Add("the notice names both sides", TeachNotice("Player").Contains("Recorded:") && TeachNotice("Player").Contains("Never recorded:") && TeachNotice("Player").Contains("passwords"));
    }

    bool Shows(string name) { return Get<FrameworkElement>(name).Visibility == Visibility.Visible; }

    // Everything between "Show it how" and the saved version.
    Dictionary<string,bool> ShowingCheck() {
        var checks = new Dictionary<string,bool>();
        settings.Routines.Clear();
        ShowRoutines();
        checks.Add("no app, nothing to show", !Shows("ShowHow") && !Shows("Teach") && !Shows("Routines"));
        AskToShow("play tame impala", null);
        AskToShow(" ", "Player");
        checks.Add("it needs an app and a request", !Shows("Teach"));
        AskToShow("play tame impala", "Player");
        checks.Add("it asks before anything is watched", Shows("Teach") && Shows("TeachStart") && !Shows("TeachDone") && active == null &&
            Get<TextBlock>("TeachText").Text == TeachNotice("Player"));
        CloseTeach();
        checks.Add("saying no closes it", !Shows("Teach") && teachRequest == null);

        Action<string[]> show = lines => {
            AskToShow("play tame impala", "Player");
            BeginShowing();
            foreach (string line in lines) HearShown(PlanOf(line));
        };
        const string watching = "{\"teach\":\"watching\"}";
        show(new[] { watching, "{\"shown\":1}" });
        checks.Add("it is visible while it watches", Get<TextBlock>("Status").Text == "Watching you" && Shows("TeachDone") && !Shows("TeachStart") && buddy.IsVisible &&
            Get<TextBlock>("TeachNote").Text == "1 step so far." && tray.Text.Contains("watching"));
        HearShown(PlanOf("{\"rule\":\"A password field is never recorded. The AI takes over there.\"}"));
        checks.Add("a rule is said by name", Get<TextBlock>("TeachNote").Text.StartsWith("A password field"));
        HearShown(PlanOf("{\"teach\":\"canceled\"}"));
        Busy(false);
        EndShowing();
        checks.Add("canceled keeps nothing", routineOffer == null && !Shows("SaveRoutine") && !Shows("Teach") && Log.Text.Contains("Nothing was kept") && settings.Routines.Count == 0);

        show(new[] { watching, "{\"review\":{\"reason\":\"This request reads like it holds something private, so it is not saved.\"}}" });
        Busy(false);
        EndShowing();
        checks.Add("a refusal is said in words", Get<TextBlock>("Status").Text == "Nothing saved" && Log.Text.Contains("something private") && !Shows("SaveRoutine"));

        string plan = new JavaScriptSerializer().Serialize(SearchPlan("Search songs"));
        for (int version = 1; version <= 2; version++) {
            show(new[] { watching, "{\"shown\":3}", "{\"review\":{\"routine\":" + plan + "}}" });
            Busy(false);
            EndShowing();
            checks.Add("offered, not saved by itself: version " + version, Shows("SaveRoutine") && settings.Routines.Count == version - 1 && Log.Text.Contains("The AI does the rest"));
            SaveRoutine();
            checks.Add("saved by the user: version " + version, settings.Find("play tame impala").Version == version && settings.Routines.Count == 1 && !Shows("SaveRoutine") && Shows("Routines"));
            if (version == 1) AskToShow("run play tame impala", "Player");
            if (version == 1) checks.Add("a correction is for the same request", teachRequest == "play tame impala" && teachName == "play tame impala");
        }

        for (int i = 0; i < 2; i++) Receive(PlanOf("{\"replayed\":{\"name\":\"play tame impala\",\"ok\":false,\"step\":2,\"reason\":\"interface_changed\"}}"));
        var saved = settings.Find("play tame impala");
        checks.Add("two misfits switch it off, in words", saved.Off && Log.Text.Contains("at step 2") && Log.Text.Contains("switched off"));
        Receive(PlanOf("{\"replayed\":{\"name\":\"play tame impala\",\"ok\":false,\"reason\":\"off\"}}"));
        Receive(PlanOf("{\"routine\":" + plan + "}"));
        OfferRoutine();
        checks.Add("a run by the AI offers the next version of it", (string)Get<Button>("SaveRoutine").Content == "Save as version 3" && saved.Failed == 2);
        SaveRoutine();
        checks.Add("which is on again", !settings.Find("play tame impala").Off && settings.Find("play tame impala").Version == 3);

        var list = Get<ListBox>("SavedList");
        list.SelectedIndex = 0;
        Get<Button>("RoutineBack").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        checks.Add("the list goes back a version", settings.Routines[0].Version == 2 && Settings.Load(settingsPath).Routines[0].Version == 2 && list.SelectedItem == settings.Routines[0]);
        settings.Routines.Clear();
        ShowRoutines();
        ShowPart("SaveRoutine", false);
        routineOffer = null;
        routineName = null;
        Save();
        if (buddy.IsVisible) buddy.Close();
        return checks;
    }
}
