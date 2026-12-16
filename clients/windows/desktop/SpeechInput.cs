using System.Speech.Recognition;

static class SpeechInput {
    public static void Configure(SpeechRecognitionEngine engine) {
        engine.LoadGrammar(new DictationGrammar());
        var culture = engine.RecognizerInfo.Culture;
        if (culture.TwoLetterISOLanguageName != "en") return;
        var command = new GrammarBuilder { Culture = culture };
        command.Append(new Choices("click", "press", "select", "focus", "open"));
        command.Append("the", 0, 1);
        command.Append(new Choices("button", "text field", "search box", "menu", "link", "tab", "checkbox", "window"));
        engine.LoadGrammar(new Grammar(command) { Name = "Interface commands" });
    }
}
