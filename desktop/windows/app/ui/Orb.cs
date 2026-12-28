// 藍色的能量球：發亮的球心，外面一圈斷開的刻度環，滑鼠移上去會轉動。人物右上角和控制台左上角用同一顆。
using System.Windows.Media.Animation;
using System.Windows.Media.Effects;
using System.Windows.Shapes;

namespace AssistantSpeakerForCDesktop;

sealed class Orb : Viewbox
{
    private static readonly Color Light = Color.FromRgb(92, 219, 255);

    public Orb()
    {
        var turn = new RotateTransform();
        var ring = new Canvas { Width = 26, Height = 26, RenderTransform = turn, RenderTransformOrigin = new(0.5, 0.5) };
        foreach (var start in new[] { 0.03, 0.37, 0.70 })
        {
            ring.Children.Add(new System.Windows.Shapes.Path
            {
                Data = new PathGeometry([new PathFigure(At(start), [new ArcSegment(At(start + 0.24), new(11.2, 11.2), 0, false, SweepDirection.Clockwise, true)], false)]),
                Stroke = new SolidColorBrush(Light), StrokeThickness = 1.5, StrokeStartLineCap = PenLineCap.Round, StrokeEndLineCap = PenLineCap.Round,
            });
        }
        var core = new RadialGradientBrush { GradientOrigin = new(0.42, 0.36), Center = new(0.42, 0.36), RadiusX = 0.56, RadiusY = 0.56 };
        foreach (var (color, at) in new[] { (Colors.White, 0.0), (Light, 0.33), (Color.FromRgb(26, 107, 245), 0.66), (Color.FromRgb(8, 36, 117), 1.0) }) core.GradientStops.Add(new(color, at));
        var all = new Grid { Width = 26, Height = 26, Background = Brushes.Transparent, Effect = new DropShadowEffect { Color = Light, BlurRadius = 6, ShadowDepth = 0, Opacity = 0.75 } };
        all.Sized([
            new Ellipse { Fill = new SolidColorBrush(Color.FromRgb(5, 18, 51)) },
            new Ellipse { Fill = core, Margin = new(4.5) },
            new Ellipse { Width = 17, Height = 5.5, Stroke = Tone.Brush(0xFFFFFF, 0.45), StrokeThickness = 0.7, RenderTransform = new RotateTransform(-18), RenderTransformOrigin = new(0.5, 0.5) },
            ring,
        ]);
        Child = all;
        void Spin(double to) => turn.BeginAnimation(RotateTransform.AngleProperty, new DoubleAnimation(to, TimeSpan.FromSeconds(0.7)) { EasingFunction = new CubicEase { EasingMode = EasingMode.EaseInOut } });
        all.MouseEnter += (_, _) => Spin(120);
        all.MouseLeave += (_, _) => Spin(0);
    }

    /// <summary>圓周上的一點：0 是最右邊，順時針轉一圈是 1。</summary>
    private static Point At(double turn) => new(13 + 11.2 * Math.Cos(turn * 2 * Math.PI), 13 + 11.2 * Math.Sin(turn * 2 * Math.PI));
}
