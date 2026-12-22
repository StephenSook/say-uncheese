import SwiftUI

struct LayerArt: View {
    let layers: [CardLayer]
    var card = false
    var stretch = false
    var scaleLines = false

    var body: some View {
        Canvas { context, size in
            let box = card ? CardArt.size : CGSize(width: 100, height: 100)
            let scale = min(size.width / box.width, size.height / box.height)
            let sx = stretch ? size.width / box.width : scale
            let sy = stretch ? size.height / box.height : scale
            let fit = CGAffineTransform(a: sx, b: 0, c: 0, d: sy,
                                        tx: (size.width - box.width * sx) / 2,
                                        ty: (size.height - box.height * sy) / 2)
            for layer in layers {
                let path = layer.path.applying(fit)
                if let fill = layer.fill { context.fill(path, with: .color(fill)) }
                if let line = layer.line {
                    let width = card || scaleLines ? layer.width * scale : layer.width
                    context.stroke(path, with: .color(line),
                                   style: .init(lineWidth: width, lineCap: .round, lineJoin: .round))
                }
            }
        }
        .accessibilityHidden(true)
        .allowsHitTesting(false)
    }
}

struct PlainArt: View {
    let item: PlainItem

    var body: some View {
        LayerArt(layers: item == .envelope ? CardArt.envelope : CardArt.tag)
    }
}

struct Studio: View {
    var window = false

    var body: some View {
        GeometryReader { box in
            let size = box.size
            ZStack(alignment: .bottom) {
                LayerArt(layers: CardArt.helper)
                    .frame(width: size.width * (window ? 0.6 : 1),
                           height: size.height * (window ? 0.7 : 0.93))
                    .padding(.bottom, size.height * 0.09)
                LayerArt(layers: CardArt.table, stretch: true)
                    .frame(width: size.width * (window ? 0.82 : 1), height: size.height * 0.17)
            }
            .frame(width: size.width, height: size.height, alignment: .bottom)
        }
    }
}
