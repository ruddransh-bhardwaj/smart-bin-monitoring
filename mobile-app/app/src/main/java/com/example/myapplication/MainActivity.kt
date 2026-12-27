package com.example.myapplication

import android.content.Context
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.example.myapplication.ui.theme.MyApplicationTheme
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL

private const val BASE_URL = "http://127.0.0.1:8000"
private const val PREFS_NAME = "smartbin_prefs"

data class WorkerTask(
    val taskId: Int,
    val binId: String,
    val status: String,
    val priority: String
)

private val NEXT_STATUS = mapOf(
    "Assigned" to "Accepted",
    "Accepted" to "In Progress",
    "In Progress" to "Collected"
)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            MyApplicationTheme {
                SmartBinWorkerScreen()
            }
        }
    }
}

private fun extractPositiveUserId(obj: JSONObject?): Int? {
    if (obj == null) return null
    val raw = obj.optInt("user_id", -1)
    if (raw > 0) return raw
    val alt = obj.optInt("id", -1)
    return if (alt > 0) alt else null
}

private fun httpJson(
    method: String,
    path: String,
    token: String? = null,
    body: String? = null
): Pair<Int, String> {
    val conn = (URL("$BASE_URL$path").openConnection() as HttpURLConnection).apply {
        requestMethod = method
        connectTimeout = 10_000
        readTimeout = 10_000
        setRequestProperty("Content-Type", "application/json")
        if (!token.isNullOrBlank()) {
            setRequestProperty("Authorization", "Bearer $token")
        }
        if (body != null) {
            doOutput = true
            OutputStreamWriter(outputStream, Charsets.UTF_8).use { it.write(body) }
        }
    }
    val code = conn.responseCode
    val stream = if (code in 200..299) conn.inputStream else conn.errorStream
    val text = stream?.let { BufferedReader(InputStreamReader(it)).use { r -> r.readText() } } ?: ""
    conn.disconnect()
    return code to text
}

private suspend fun apiFetchMe(token: String): Pair<Int?, String> =
    withContext(Dispatchers.IO) {
        val (code, text) = httpJson("GET", "/api/auth/me", token = token)
        if (code !in 200..299) return@withContext null to "employee"
        val json = if (text.isNotBlank()) JSONObject(text) else JSONObject()
        val userObj = json.optJSONObject("user") ?: json
        val uid = extractPositiveUserId(userObj)
        val role = userObj.optString("role", json.optString("role", "employee"))
        uid to role
    }

private suspend fun apiLogin(email: String, password: String): Triple<String, Int?, String> =
    withContext(Dispatchers.IO) {
        val payload = JSONObject().put("email", email).put("password", password).toString()
        val (code, text) = httpJson("POST", "/api/auth/login", body = payload)
        val json = if (text.isNotBlank()) JSONObject(text) else JSONObject()
        if (code !in 200..299) {
            error(json.optString("detail", "Login failed ($code)"))
        }
        val token = json.getString("access_token")
        val userObj = json.optJSONObject("user")
        var userId = extractPositiveUserId(userObj) ?: extractPositiveUserId(json)
        var role = userObj?.optString("role", "")?.takeIf { it.isNotBlank() }
            ?: json.optString("role", "employee")

        if (userId == null) {
            val (meId, meRole) = apiFetchMe(token)
            userId = meId
            if (meRole.isNotBlank()) role = meRole
        }
        Triple(token, userId, role)
    }

private suspend fun apiFetchTasks(token: String, employeeId: Int?, showAll: Boolean): List<WorkerTask> =
    withContext(Dispatchers.IO) {
        val path = if (!showAll && employeeId != null && employeeId > 0) {
            "/api/tasks?employee_id=$employeeId"
        } else {
            "/api/tasks"
        }
        val (code, text) = httpJson("GET", path, token = token)
        if (code !in 200..299) error("Failed to fetch tasks ($code): $text")
        val arr = JSONArray(text)
        buildList {
            for (i in 0 until arr.length()) {
                val obj = arr.getJSONObject(i)
                add(
                    WorkerTask(
                        taskId = obj.getInt("task_id"),
                        binId = obj.optString("bin_id", "BIN"),
                        status = obj.optString("status", "Assigned"),
                        priority = obj.optString("priority", "normal")
                    )
                )
            }
        }
    }

private suspend fun apiUpdateStatus(
    token: String,
    taskId: Int,
    status: String,
    photoUrl: String? = null
) = withContext(Dispatchers.IO) {
    val payload = JSONObject().put("status", status)
    if (!photoUrl.isNullOrBlank()) {
        payload.put("photo_url", photoUrl.trim())
    }
    val (code, text) = httpJson(
        "PATCH",
        "/api/tasks/$taskId/status",
        token = token,
        body = payload.toString()
    )
    if (code !in 200..299) error("Status update failed ($code): $text")
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SmartBinWorkerScreen() {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE) }
    val scope = rememberCoroutineScope()

    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var token by remember { mutableStateOf(prefs.getString("token", null)) }
    var employeeId by remember {
        mutableStateOf(prefs.getInt("user_id", -1).takeIf { it > 0 })
    }
    var role by remember { mutableStateOf(prefs.getString("role", "employee") ?: "employee") }
    var showAll by remember { mutableStateOf(false) }
    var tasks by remember { mutableStateOf<List<WorkerTask>>(emptyList()) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val proofUrls = remember { mutableStateMapOf<Int, String>() }

    fun refreshTasks(activeToken: String, uid: Int?, allMode: Boolean) {
        scope.launch {
            loading = true
            error = null
            try {
                var resolvedUid = uid
                if (resolvedUid == null) {
                    val (meId, meRole) = apiFetchMe(activeToken)
                    resolvedUid = meId
                    role = meRole
                    if (meId != null) {
                        prefs.edit().putInt("user_id", meId).putString("role", meRole).apply()
                        employeeId = meId
                    }
                }
                tasks = apiFetchTasks(activeToken, resolvedUid, allMode)
            } catch (e: Exception) {
                error = e.message ?: "Refresh failed"
            } finally {
                loading = false
            }
        }
    }

    LaunchedEffect(token, showAll) {
        val activeToken = token
        if (!activeToken.isNullOrBlank()) {
            refreshTasks(activeToken, employeeId, showAll)
        }
    }

    if (token.isNullOrBlank()) {
        Scaffold(topBar = { TopAppBar(title = { Text("Worker Login") }) }) { inner ->
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(inner)
                    .padding(20.dp),
                verticalArrangement = Arrangement.Center
            ) {
                if (error != null) {
                    Text(error!!, color = MaterialTheme.colorScheme.error)
                    Spacer(Modifier.height(10.dp))
                }
                OutlinedTextField(
                    value = email,
                    onValueChange = { email = it },
                    label = { Text("Email") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
                Spacer(Modifier.height(12.dp))
                OutlinedTextField(
                    value = password,
                    onValueChange = { password = it },
                    label = { Text("Password") },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    modifier = Modifier.fillMaxWidth()
                )
                Spacer(Modifier.height(18.dp))
                Button(
                    enabled = !loading,
                    onClick = {
                        scope.launch {
                            loading = true
                            error = null
                            try {
                                val (tok, uid, userRole) = apiLogin(email.trim(), password)
                                prefs.edit()
                                    .putString("token", tok)
                                    .putString("role", userRole)
                                    .apply {
                                        if (uid != null && uid > 0) {
                                            putInt("user_id", uid)
                                        } else {
                                            remove("user_id")
                                        }
                                    }
                                    .apply()
                                token = tok
                                employeeId = uid
                                role = userRole
                                password = ""
                                tasks = apiFetchTasks(tok, uid, showAll)
                            } catch (e: Exception) {
                                error = e.message ?: "Login error"
                            } finally {
                                loading = false
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text(if (loading) "Signing in..." else "Sign In")
                }
            }
        }
        return
    }

    val activeToken = token!!
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("SmartBin Tasks ($role)") },
                actions = {
                    IconButton(onClick = { refreshTasks(activeToken, employeeId, showAll) }) {
                        Text("↻")
                    }
                    IconButton(onClick = {
                        prefs.edit().clear().apply()
                        token = null
                        employeeId = null
                        role = "employee"
                        tasks = emptyList()
                    }) {
                        Text("Out")
                    }
                }
            )
        }
    ) { inner ->
        if (loading && tasks.isEmpty()) {
            Column(
                modifier = Modifier.fillMaxSize().padding(inner),
                verticalArrangement = Arrangement.Center
            ) { CircularProgressIndicator() }
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize().padding(inner),
                contentPadding = PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                item {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        FilterChip(
                            selected = !showAll,
                            onClick = { showAll = false },
                            label = { Text("My Tasks") }
                        )
                        FilterChip(
                            selected = showAll,
                            onClick = { showAll = true },
                            label = { Text("All Tasks") }
                        )
                    }
                }
                if (error != null) {
                    item { Text(error!!, color = MaterialTheme.colorScheme.error) }
                }
                if (!loading && tasks.isEmpty()) {
                    item {
                        Card(modifier = Modifier.fillMaxWidth()) {
                            Text(
                                text = if (showAll) {
                                    "No tasks found in backend."
                                } else {
                                    "No tasks assigned to user_id=${employeeId ?: "unassigned"}. Try All Tasks."
                                },
                                modifier = Modifier.padding(14.dp),
                                style = MaterialTheme.typography.bodyMedium
                            )
                        }
                    }
                }
                items(tasks, key = { it.taskId }) { task ->
                    val next = NEXT_STATUS[task.status]
                    Card(modifier = Modifier.fillMaxWidth()) {
                        Column(modifier = Modifier.fillMaxWidth().padding(14.dp)) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween
                            ) {
                                Column {
                                    Text("#${task.taskId} · ${task.binId}", style = MaterialTheme.typography.titleMedium)
                                    Text("Status: ${task.status} · ${task.priority}", style = MaterialTheme.typography.bodySmall)
                                }
                                if (next != null) {
                                    Button(onClick = {
                                        scope.launch {
                                            error = null
                                            try {
                                                val photo = if (next == "Collected") proofUrls[task.taskId] else null
                                                apiUpdateStatus(activeToken, task.taskId, next, photo)
                                                tasks = apiFetchTasks(activeToken, employeeId, showAll)
                                            } catch (e: Exception) {
                                                error = e.message ?: "Update failed"
                                            }
                                        }
                                    }) {
                                        Text(next)
                                    }
                                } else {
                                    Text(task.status, color = MaterialTheme.colorScheme.primary)
                                }
                            }
                            if (task.status == "In Progress") {
                                Spacer(Modifier.height(8.dp))
                                OutlinedTextField(
                                    value = proofUrls[task.taskId] ?: "",
                                    onValueChange = { proofUrls[task.taskId] = it },
                                    label = { Text("Optional proof photo URL") },
                                    singleLine = true,
                                    modifier = Modifier.fillMaxWidth()
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}
