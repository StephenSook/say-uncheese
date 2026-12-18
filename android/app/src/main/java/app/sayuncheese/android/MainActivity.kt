package app.sayuncheese.android

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.sp

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { Shell() }
    }
}

// The shell's two colours are the shared tokens paper-eggnog and ink-chimney; ShellTest checks them
// against design/tokens.json.
internal val Paper = Color(0xFFFDF3E1)
internal val Ink = Color(0xFF1C1512)

@Composable
fun Shell() {
    Box(Modifier.fillMaxSize().background(Paper), contentAlignment = Alignment.Center) {
        Text(text = "Say Uncheese", color = Ink, fontSize = 32.sp)
    }
}
