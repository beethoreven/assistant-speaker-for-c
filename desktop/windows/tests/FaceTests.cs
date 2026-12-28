// 表情和心情的規則，跟 src/face.rs、src/mood.rs 的測試一一對應：改了一邊，兩邊都要改。
using System.Text.Json;

namespace AssistantSpeakerForCDesktop;

[TestClass]
public class FaceTests
{
    private static Profile Read(string json) => JsonSerializer.Deserialize<Profile>(json, Store.Snake)!;

    private static Profile Stern => Read("""
        {"limits": {"ParamMouthForm": [-1, -0.22], "ParamEyeLSmile": [0, 0]},
         "replace": {"微笑": "認可", "大笑": "認可"},
         "expressions": {"認可": {"ParamMouthForm": 0.9, "ParamBrowLY": 0.3}}}
        """);

    [TestMethod]
    public void A_character_who_never_smiles_shows_another_face_instead()
    {
        var faces = new Faces(Stern);
        Assert.AreEqual("認可", faces.Pick("微笑").Name);
        Assert.AreEqual("認可", faces.Pick("大笑").Name);
        Assert.DoesNotContain("微笑", faces.Names());
        CollectionAssert.AreEqual(new[] { "平常", "微笑", "大笑" }, faces.AllNames()[..3]);
        Assert.AreNotSame(faces.Exact("微笑"), faces.Pick("微笑").Face); // 試的時候看得到原本的
        Assert.AreSame(faces.Exact("沒有這種"), faces.Pick("平常").Face);
    }

    [TestMethod]
    public void Limits_hold_for_every_face_even_ones_that_do_not_mention_the_parameter()
    {
        var faces = new Faces(Stern);
        foreach (var name in faces.Names())
        {
            Assert.IsLessThanOrEqualTo(-0.22f, faces.Pick(name).Face["ParamMouthForm"], $"{name} 的嘴角上揚了");
            Assert.AreEqual(0, faces.Pick(name).Face["ParamEyeLSmile"]);
        }
    }

    [TestMethod]
    public void Front_only_removes_every_head_and_body_turn()
    {
        Assert.IsTrue(new Faces(new()).Parameters().All(id => !id.Contains("Angle") || id.StartsWith("ParamBrow")));
        Assert.Contains("ParamAngleX", new Faces(new() { FrontOnly = false }).Parameters());
    }

    [TestMethod]
    public void Unknown_or_circular_names_fall_back_to_neutral()
    {
        Assert.AreEqual(Faces.Neutral, new Faces(new()).Pick("沒有這種").Name);
        Assert.AreEqual(Faces.Neutral, new Faces(Read("""{"replace": {"微笑": "大笑", "大笑": "微笑"}}""")).Pick("微笑").Name);
    }

    [TestMethod]
    public void A_style_changes_every_face_but_the_default_changes_nothing()
    {
        var plain = new Faces(new());
        static Faces With(Nature style) => new(new() { Style = style });
        foreach (var name in plain.AllNames()) CollectionAssert.AreEquivalent(plain.Exact(name), With(new()).Exact(name));
        var cold = With(new(Smile: 0, Energy: 0.5f, Eyes: 0.8f, Mouth: 0.2f));
        Assert.IsTrue(cold.AllNames().Select(cold.Exact).All(face => face["ParamMouthForm"] <= 0 && face["ParamEyeLOpen"] <= 1));
        Assert.AreEqual(0, cold.Exact("微笑")["ParamEyeLSmile"]);
        Assert.IsLessThan(plain.Exact("驚訝")["ParamBrowLY"], cold.Exact("驚訝")["ParamBrowLY"]);
        Assert.IsLessThan(plain.Exact("想睡")["ParamEyeLOpen"], With(new(Energy: 1.4f)).Exact("想睡")["ParamEyeLOpen"]); // 差距放大，不是眼睛變大
    }

    // ---- 心情 ----

    [TestMethod]
    public void Follows_the_work_from_thinking_to_done_to_idle()
    {
        var mood = new Mood(0);
        Assert.AreEqual("平常", mood.Face(0));
        mood.Work("a", Work.Thinking, 0);
        Assert.AreEqual("思考", mood.Face(60));
        mood.Work("a", Work.Done, 61);
        Assert.AreEqual("微笑", mood.Face(62));
        Assert.AreEqual("平常", mood.Face(70));
        Assert.AreEqual("想睡", mood.Face(61 + 601));
    }

    [TestMethod]
    public void Keeps_thinking_while_another_session_still_works()
    {
        var mood = new Mood(0);
        mood.Work("a", Work.Thinking, 0);
        mood.Work("b", Work.Thinking, 0);
        mood.Work("a", Work.Done, 5);
        Assert.AreEqual("思考", mood.Face(20));
    }

    [TestMethod]
    public void The_spoken_face_wins_and_then_returns_to_neutral()
    {
        var mood = new Mood(0);
        mood.Work("a", Work.Done, 0);
        mood.Speak("難過", 0);
        Assert.AreEqual("難過", mood.Face(1));
        mood.TryOn("驚訝", 1);
        Assert.IsTrue(mood.Trying(1) && !mood.Trying(5));
        Assert.AreEqual("驚訝", mood.Face(1));
        Assert.AreEqual("難過", mood.Face(5));
        mood.Quiet(6);
        Assert.AreEqual("平常", mood.Face(7));
    }

    [TestMethod]
    public void A_lost_ending_does_not_leave_it_thinking_forever()
    {
        var mood = new Mood(0);
        mood.Work("a", Work.Thinking, 0);
        Assert.AreNotEqual("思考", mood.Face(16 * 60));
        // 但是真的還在忙的，忙再久都不會睡著
        mood.Busy(true, 0);
        Assert.AreEqual("思考", mood.Face(60 * 60));
        mood.Busy(false, 60 * 60);
        Assert.AreEqual("平常", mood.Face(60 * 60 + 5));
    }
}
